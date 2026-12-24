"""The pages that checks and extractions read, as the judge sees them.

A :class:`PageLoader` serves the pages of one answer from the task's cache
(:class:`~mind2web2.utils.cache_filesys.CacheFileSys`).  A page that is not in
the cache yet is captured live and stored first, and one whose capture failed is
unavailable.  A page's text is cut to a maximum length, and its screenshots are
scaled down and split into parts that the judge reads at full scale
(:class:`~mind2web2.config.EvaluatorConfig`).

Live captures of a whole run share one browser: see :func:`shared_browser`.
"""
from __future__ import annotations

import asyncio
import base64
import io
import logging
from collections import OrderedDict, defaultdict
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import AsyncIterator, Dict, Iterator, List, Optional

from PIL import Image

from .config import EvaluatorConfig
from .crawl import capture_page
from .harness import HarnessError, raise_noted_failure
from .llm_client.judge import JudgeUsage
from .utils.cache_filesys import CacheFileSys, Entry
from .utils.page_info_retrieval import BatchBrowserManager
from .utils.pdf import MAX_IMAGE_PAGES, pdf_pages
from .utils.url_tools import page_key, web_url

TRUNCATION_MARKER = "\n… [CONTENT TRUNCATED]"


@dataclass(frozen=True)
class Page:
    """A page as the judge sees it.

    ``images`` are base64 JPEGs of its screenshot, or of a PDF's pages, from top
    to bottom.  ``split`` says whether one of them was too tall and was split
    into overlapping parts.
    """

    url: str
    text: str
    images: tuple[str, ...] = ()
    split: bool = False


class PageLoader:
    """Loads the pages of one answer.

    :meth:`load` returns ``None`` for a page that is unavailable.  The last few
    pages loaded are kept, since scripts check several claims against one page.
    ``versions`` tells which capture of each page the evaluation used
    (:attr:`Entry.version <mind2web2.utils.cache_filesys.Entry.version>`, by
    page key).

    A failure of the environment raises :class:`~mind2web2.harness.HarnessError`.
    ``semaphore`` bounds the live captures.  The browser is ``browser``, else the
    one shared through :func:`shared_browser`, else one of this loader's own,
    which :meth:`close` stops.
    """

    KEPT_PAGES = 8

    def __init__(self, cache: CacheFileSys, semaphore: asyncio.Semaphore, *, usage: JudgeUsage,
                 logger: logging.Logger, config: EvaluatorConfig, browser: Optional[BatchBrowserManager] = None):
        self.cache = cache
        self.semaphore = semaphore
        self.usage = usage
        self.logger = logger
        self.config = config
        browser = browser or _shared_browser.get()
        self._owns_browser = browser is None
        self.browser = browser or _new_browser()
        self.versions: Dict[str, str] = {}
        self._pages: OrderedDict[str, Page] = OrderedDict()
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def close(self) -> None:
        """Stop the browser if this loader created it."""
        if self._owns_browser:
            await self.browser.stop()

    async def load(self, url: str) -> Optional[Page]:
        """The page at ``url``, or ``None`` if it is unavailable: its capture failed, or ``url`` is no web page's URL.

        A failed capture is not repeated, also when it happened during the
        crawl or an earlier evaluation, so that an answer's result does not
        depend on when it is evaluated.
        """
        raise_noted_failure()
        try:
            url = web_url(url)
        except ValueError as exc:
            self.logger.warning(f"A page is unavailable: {exc}")
            return None
        key = page_key(url)
        async with self._locks[key]:  # concurrent checks of one page capture and prepare it once
            if key in self._pages:
                self._pages.move_to_end(key)
                return self._pages[key]
            try:
                page = await self._load(url)
            except Exception as exc:
                error = f"Loading {url} failed because of the evaluation environment: {type(exc).__name__}: {exc}"
                self.logger.error(f"{error}; the answer will not be scored", exc_info=exc)
                raise HarnessError(error) from exc
            if page is not None:
                self._pages[key] = page
                while len(self._pages) > self.KEPT_PAGES:
                    self._pages.popitem(last=False)
            return page

    async def _load(self, url: str) -> Optional[Page]:
        entry = self.cache.lookup(url)
        if entry is None:
            self.logger.warning(f"{url} is not in the cache; capturing it live")
            async with self.semaphore:
                entry = await capture_page([url], self.cache, self.browser, self.logger)
        self.versions[page_key(url)] = entry.version
        if not entry.stored:
            self.logger.warning(f"{url} is unavailable: its capture failed ({entry.reason})")
            return None
        # Reading and re-encoding images in the event loop would stall concurrent evaluations
        page = await asyncio.to_thread(read_page, self.cache, url, entry, self.config, self.logger)
        if page is not None:
            self.logger.debug(f"Loaded {url}: {len(page.text)} characters of text, {len(page.images)} images")
        return page


def read_page(cache: CacheFileSys, url: str, entry: Entry, config: EvaluatorConfig, logger: logging.Logger
              ) -> Optional[Page]:
    """A stored page as the judge sees it, or ``None`` if it cannot be read at all."""
    return _read_pdf(cache, url, entry, config, logger) if entry.type == "pdf" else _read_web(cache, url, entry, config,
                                                                                              logger)


def _read_web(cache: CacheFileSys, url: str, entry: Entry, config: EvaluatorConfig, logger: logging.Logger) -> Page:
    text = cache.text(entry)
    screenshot = cache.screenshot(entry)
    try:
        with Image.open(io.BytesIO(screenshot)) as image:
            images = _encode(image.convert("RGB"), config)
    except Exception as exc:  # sent unchanged, the image could exceed the size limits
        logger.warning(f"Left out the screenshot of {url}, which could not be processed: {exc}")
        images = []
    return Page(url, truncate(text, config.max_text_bytes), tuple(images), split=len(images) > 1)


def _read_pdf(cache: CacheFileSys, url: str, entry: Entry, config: EvaluatorConfig, logger: logging.Logger
              ) -> Optional[Page]:
    data = cache.pdf(entry)
    budget = config.max_text_bytes
    texts: List[str] = []
    images: List[str] = []
    split = False
    size = 0
    try:
        for text, image in pdf_pages(data, config.image_max_width):
            texts.append(text)
            size += len(text.encode("utf-8", errors="replace"))
            if image is not None and len(images) < MAX_IMAGE_PAGES:
                parts = _encode(image, config)
                images += parts
                split = split or len(parts) > 1
            if size > budget and image is None:  # later pages would be cut off
                break
    except Exception as exc:
        logger.warning(f"The PDF at {url} cannot be read beyond its first {len(texts)} pages: {exc}")
    if not texts:
        return None
    return Page(url, truncate("\n".join(texts), budget), tuple(images), split)


def _encode(image: Image.Image, config: EvaluatorConfig) -> List[str]:
    """``image`` as base64 JPEGs within the configured size: scaled down to the width, then split by height."""
    if image.width > config.image_max_width:
        height = max(1, int(image.height * config.image_max_width / image.width))
        image = image.resize((config.image_max_width, height), Image.LANCZOS)
    encoded = []
    for part in split_screenshot(image, config.image_part_height, config.image_part_overlap, config.image_max_parts):
        buffer = io.BytesIO()
        part.save(buffer, format="JPEG", quality=config.jpeg_quality, optimize=True)
        encoded.append(base64.b64encode(buffer.getvalue()).decode())
    return encoded


def truncate(text: str, max_bytes: int) -> str:
    """``text`` cut off after ``max_bytes`` bytes of UTF-8, with :data:`TRUNCATION_MARKER` appended if it is longer.

    Characters that UTF-8 cannot encode (lone surrogates, which some PDFs yield) become question marks.
    """
    data = text.encode("utf-8", errors="replace")
    if len(data) <= max_bytes:
        return data.decode("utf-8")
    return data[:max_bytes].decode("utf-8", errors="ignore") + TRUNCATION_MARKER


def split_screenshot(image: Image.Image, part_height: int, overlap: int, max_parts: int) -> List[Image.Image]:
    """``image`` as parts of at most ``part_height`` pixels, top to bottom, each overlapping the previous one by ``overlap`` pixels.

    An image no taller than ``part_height`` is returned as its only part.  At
    most ``max_parts`` parts are made, so an image taller than
    ``part_height + (max_parts - 1) * (part_height - overlap)`` pixels loses its bottom.
    """
    parts: List[Image.Image] = []
    top = 0
    while len(parts) < max_parts:
        bottom = min(top + part_height, image.height)
        parts.append(image.crop((0, top, image.width, bottom)))
        if bottom == image.height:
            break
        top = bottom - overlap
    return parts


# --------------------------------------------------------------------------- #
# The browser for live captures                                               #
# --------------------------------------------------------------------------- #

_shared_browser: ContextVar[Optional[BatchBrowserManager]] = ContextVar("mind2web2_shared_browser", default=None)


def _new_browser(max_concurrent_pages: int = 5) -> BatchBrowserManager:
    """A browser that is launched when the first page has to be captured."""
    return BatchBrowserManager(max_concurrent_pages=max_concurrent_pages, max_retries=1)


@contextmanager
def shared_browser(manager: BatchBrowserManager) -> Iterator[BatchBrowserManager]:
    """Make every page loader created inside the ``with`` block capture live pages with ``manager``.

    Eval scripts create their evaluators themselves and pass no browser.  A
    runner that evaluates many answers wraps them in this block so that all of
    them share one browser, which opens at most ``manager.max_concurrent_pages``
    pages in total; the runner stops it at the end.  An evaluator created
    outside such a block has its own browser, which
    :meth:`mind2web2.evaluator.Evaluator.close` stops.  The setting is a context
    variable, so it also reaches asyncio tasks created inside the block.
    """
    token = _shared_browser.set(manager)
    try:
        yield manager
    finally:
        _shared_browser.reset(token)


@asynccontextmanager
async def browser_for_run(max_concurrent_pages: int = 5) -> AsyncIterator[None]:
    """Share one browser among the evaluators created inside this block, unless one is already shared.

    Outside :func:`shared_browser`, a browser with at most
    ``max_concurrent_pages`` pages open is shared for the block and stopped at
    its end; it is launched only if a page has to be captured live.  Inside
    :func:`shared_browser`, the block uses that browser and stops nothing.
    """
    if _shared_browser.get() is not None:
        yield
        return
    manager = _new_browser(max_concurrent_pages)
    try:
        with shared_browser(manager):
            yield
    finally:
        await manager.stop()
