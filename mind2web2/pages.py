"""The pages that checks and extractions read, as the judge sees them.

A :class:`PageLoader` serves the pages of one answer from the task's cache
(:class:`~mind2web2.utils.cache_filesys.CacheFileSys`).  A URL that the cache
does not know yet is captured live and stored first, and one whose capture
failed is unavailable.  A page's text is cut to a maximum length, and its
screenshots are scaled down and split into parts that the judge reads at full
scale (:class:`~mind2web2.config.EvaluatorConfig`).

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
from typing import AsyncIterator, Iterator, List, Optional
from urllib.parse import urlsplit

from PIL import Image

from .api_tools.tool_pdf import MAX_IMAGE_PAGES, download_pdf, is_pdf, pdf_pages
from .config import EvaluatorConfig
from .llm_client.judge import JudgeError, JudgeUsage
from .utils.cache_filesys import CacheFileSys
from .utils.misc import normalize_url_markdown
from .utils.page_info_retrieval import BatchBrowserManager

TRUNCATION_MARKER = "\n… [CONTENT TRUNCATED]"


class HarnessError(JudgeError):
    """The evaluation environment failed while loading a page, so the answer cannot be scored now.

    Raised when the browser cannot be launched, when the task's page cache
    cannot be read or written, and for any other error that loading a page was
    not expected to raise.  Such a failure says nothing about the answer, so it
    must not fail the check that loaded the page.  It subclasses
    :class:`JudgeError` so that every handler that lets a judge failure
    propagate does the same for it: the answer is reported as not scored and
    evaluated again on the next run.
    """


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

    A failure of the environment raises :class:`HarnessError`, is logged, and is
    counted in ``usage.harness_failures``; after one, later loads raise it at
    once.  ``semaphore`` bounds the live captures.  The browser is ``browser``,
    else the one shared through :func:`shared_browser`, else one of this loader's
    own, which :meth:`close` stops.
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
        self._pages: OrderedDict[str, Page] = OrderedDict()
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def close(self) -> None:
        """Stop the browser if this loader created it."""
        if self._owns_browser:
            await self.browser.stop()

    async def load(self, url: str) -> Optional[Page]:
        """The page at ``url``, or ``None`` if it is unavailable: its capture failed, or ``url`` cannot be parsed.

        A failed capture is not repeated, also when it happened during the
        crawl or an earlier evaluation, so that an answer's result does not
        depend on when it is evaluated.
        """
        if not url:  # the script found no URL where it expected one
            self.logger.warning("A page is unavailable: its URL is empty")
            return None
        if self.usage.harness_failures:
            raise HarnessError("An earlier page load for this answer failed because of the evaluation "
                               "environment; no further pages are loaded for it")
        url = normalize_url_markdown(url)
        async with self._locks[url]:  # concurrent checks of one page capture and prepare it once
            if url in self._pages:
                self._pages.move_to_end(url)
                return self._pages[url]
            try:
                page = await self._load(url)
            except Exception as exc:
                self.usage.harness_failures += 1
                error = f"Loading {url} failed because of the evaluation environment: {type(exc).__name__}: {exc}"
                self.logger.error(f"{error}; the answer will not be scored", exc_info=exc)
                raise HarnessError(error) from exc
            if page is not None:
                self._pages[url] = page
                while len(self._pages) > self.KEPT_PAGES:
                    self._pages.popitem(last=False)
            return page

    async def _load(self, url: str) -> Optional[Page]:
        try:
            urlsplit(url)
        except ValueError as exc:
            self.logger.warning(f"{url} is unavailable: it cannot be parsed ({exc})")
            return None
        content_type = self.cache.has(url)
        if content_type is None:
            if (failure := self.cache.failure(url)) is not None:
                self.logger.warning(f"{url} is unavailable: its capture failed ({failure['reason']})")
                return None
            self.logger.warning(f"{url} is not in the cache; capturing it live")
            if not await self._capture(url):
                return None
            content_type = self.cache.has(url)
        # Reading and re-encoding images in the event loop would stall concurrent evaluations
        page = await asyncio.to_thread(self._read_pdf if content_type == "pdf" else self._read_web, url)
        if page is not None:
            self.logger.debug(f"Loaded {url}: {len(page.text)} characters of text, {len(page.images)} images")
        return page

    async def _capture(self, url: str) -> bool:
        """Fetch ``url`` and store what it serves, a PDF or a web page, or the reason why that failed."""
        async with self.semaphore:
            if await is_pdf(url):
                if (downloaded := await download_pdf(url)) is not None:
                    await asyncio.to_thread(self.cache.put_pdf, url, *downloaded)
                    return True
                self.logger.debug(f"{url} did not return a PDF; loading it in the browser")
            # A page that fails to load is reported in the Capture; an exception means that the browser failed
            capture = await self.browser.capture(url, self.logger)
        if not capture.ok:
            self.logger.warning(f"Could not capture {url}: {capture.error}")
            await asyncio.to_thread(self.cache.record_failure, url, capture.error, blocked=capture.blocked)
            return False
        await asyncio.to_thread(self.cache.put_web, url, capture.text, capture.screenshot_b64, capture.final_url)
        return True

    def _read_web(self, url: str) -> Page:
        text, screenshot = self.cache.get_web(url)
        try:
            with Image.open(io.BytesIO(screenshot)) as image:
                images = self._encode(image.convert("RGB"))
        except Exception as exc:  # sent unchanged, the image could exceed the size limits
            self.logger.warning(f"Left out the screenshot of {url}, which could not be processed: {exc}")
            images = []
        return Page(url, truncate(text, self.config.max_text_bytes), tuple(images), split=len(images) > 1)

    def _read_pdf(self, url: str) -> Optional[Page]:
        data = self.cache.get_pdf(url)
        budget = self.config.max_text_bytes
        texts: List[str] = []
        images: List[str] = []
        split = False
        size = 0
        try:
            for text, image in pdf_pages(data, self.config.image_max_width):
                texts.append(text)
                size += len(text.encode("utf-8", errors="replace"))
                if image is not None and len(images) < MAX_IMAGE_PAGES:
                    parts = self._encode(image)
                    images += parts
                    split = split or len(parts) > 1
                if size > budget and image is None:  # later pages would be cut off
                    break
        except Exception as exc:  # pymupdf raises errors of many types
            self.logger.warning(f"The PDF at {url} cannot be read beyond its first {len(texts)} pages: {exc}")
        if not texts:
            return None
        return Page(url, truncate("\n".join(texts), budget), tuple(images), split)

    def _encode(self, image: Image.Image) -> List[str]:
        """``image`` as base64 JPEGs within the configured size: scaled down to the width, then split by height."""
        config = self.config
        if image.width > config.image_max_width:
            height = max(1, int(image.height * config.image_max_width / image.width))
            image = image.resize((config.image_max_width, height), Image.LANCZOS)
        encoded = []
        for part in split_screenshot(image, config.image_part_height, config.image_part_overlap,
                                     config.image_max_parts):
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
    return BatchBrowserManager(headless=False, max_concurrent_pages=max_concurrent_pages, max_retries=1)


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
