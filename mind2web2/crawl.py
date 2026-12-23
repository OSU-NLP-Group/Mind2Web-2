"""Cache the webpages that an agent's answers cite, so that evaluation reads them from disk.

A crawl has two stages for each task:

1. **URL discovery.** :func:`cited_pages` finds the URLs in every
   ``answer_<k>.md`` of the task with a regular expression
   (:func:`~mind2web2.utils.url_tools.regex_find_urls`) and groups the
   spellings that the task's answers use for one page: spellings that differ
   only in scheme, ``www.``, a trailing slash, the fragment, UTM parameters, or
   percent-encoding (:func:`group_url_variants`).  A URL that the expression
   misses, such as one split across lines, is captured when the evaluation
   needs it.

2. **Capture.** Each page is stored in the task's cache
   (``<cache_root>/<agent>/<task_id>/``, a :class:`CacheFileSys`): PDFs are
   downloaded, everything else is captured in the browser.  When the capture of
   a URL fails, its other spellings are tried in order, and the first one
   captured is stored under its own spelling.  The spellings of a group share
   the normalized form by which the cache's lookup matches URLs, so the page
   is found under each of them.  A URL none of whose spellings can be captured
   is recorded as a failure in the cache instead of being stored.

All tasks of a crawl share one browser, so ``max_concurrent_pages`` of the
:class:`BatchBrowserManager` bounds the pages open across the whole crawl, and
at most ``max_concurrent_urls`` URLs are processed at once, which bounds the
PDF checks and downloads that run outside the browser.
"""
from __future__ import annotations

import asyncio
import random
from collections import Counter
from dataclasses import dataclass, field
from logging import Logger
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from tqdm import tqdm

from .api_tools.tool_pdf import PDFParser, is_pdf
from .submission import list_answer_files
from .utils.cache_filesys import CacheFileSys, page_form
from .utils.page_info_retrieval import BatchBrowserManager, Capture
from .utils.url_tools import regex_find_urls, remove_utm_parameters

#: What :func:`crawl_one_page` can report for a URL.
OUTCOMES = ("cached", "skipped", "stored", "failed", "blocked", "error")


# --------------------------------------------------------------------------- #
# URL discovery                                                               #
# --------------------------------------------------------------------------- #

def group_url_variants(urls: Iterable[str]) -> List[List[str]]:
    """Group the spellings in ``urls`` that name one page, each group in order of preference.

    Two spellings name one page when
    :func:`~mind2web2.utils.url_tools.normalize_url_keep_case` gives them the
    same form: when they differ only in scheme, ``www.``, a trailing slash,
    the fragment, UTM parameters, or percent-encoding.  Spellings that differ
    in letter case are never grouped, since a server may serve different pages
    for them, and a spelling with an encoded ``#`` or ``%`` (``?q=C%23``) is
    grouped only with spellings whose storage keys the cache matches to its
    own (keys that differ at most in scheme, ``www.``, and UTM parameters),
    since decoding it can give another page's URL (``?q=C``).  Within a group,
    ``https`` spellings come first, then the shortest, then the alphabetically
    first.  Groups are returned in order of their first spelling in ``urls``,
    and a spelling given several times appears once.  A spelling that cannot be
    parsed forms a group of its own.
    """
    groups: Dict[str, List[str]] = {}
    for url in dict.fromkeys(urls):
        groups.setdefault(page_form(url), []).append(url)
    return [sorted(group, key=lambda u: (not u.startswith("https://"), len(u), u.lower())) for group in groups.values()]


def cited_pages(answers_root: Path, agent: str, task_id: str) -> Dict[str, List[str]]:
    """The pages that a task's answers cite: the preferred URL of each, with its other spellings in order of preference."""
    answers = list_answer_files(answers_root / agent / task_id)
    texts = [answer.path.read_text(encoding="utf-8") for answer in answers]
    groups = group_url_variants(url for text in texts for url in regex_find_urls(text))
    return {preferred: others for preferred, *others in groups}


# --------------------------------------------------------------------------- #
# Capture                                                                     #
# --------------------------------------------------------------------------- #

async def crawl_one_page(
        url: str,
        cache: CacheFileSys,
        pdf_parser: PDFParser,
        browser_manager: BatchBrowserManager,
        logger: Logger,
        retry_failed: bool = False,
        variants: Sequence[str] = (),
) -> str:
    """Cache one page: download it if it is a PDF, otherwise capture it in the shared browser.

    ``variants`` are other spellings of the page (see :func:`group_url_variants`).
    When the capture of ``url`` fails, they are tried in order, and the first
    one captured is stored.  If none can be captured, one failure is recorded
    in the cache, under ``url``, with the reason of each spelling tried; it
    counts as a refusal only when every spelling was refused.

    The page is skipped when the cache holds a page for ``url`` and, unless
    ``retry_failed``, when it holds a failure record for it, both looked up
    with ``ignore_case=False`` (see :meth:`CacheFileSys.lookup`): a page or
    record under a URL that differs in letter case does not count, since it
    may be a different page.  Every step has its own time limit, so no URL
    can stall the crawl.

    Returns what happened: ``"cached"`` (already cached), ``"skipped"`` (a
    failure record, not retried), ``"stored"``, ``"failed"``, ``"blocked"``
    (every spelling was refused), or ``"error"`` (an unexpected exception,
    which is logged).
    """
    try:
        if cache.lookup(url, ignore_case=False) is not None:
            return "cached"
        if not retry_failed and cache.failure(url, ignore_case=False) is not None:
            return "skipped"
        url = remove_utm_parameters(url)
        failed: List[Tuple[str, Capture]] = []
        for spelling in dict.fromkeys([url, *map(remove_utm_parameters, variants)]):
            capture = await _store_page(spelling, cache, pdf_parser, browser_manager, logger)
            if capture is None:
                if failed:
                    logger.info(f"Stored {url} from its spelling {spelling}")
                return "stored"
            failed.append((spelling, capture))
        reason = "; ".join([failed[0][1].error] + [f"also tried {s}: {c.error}" for s, c in failed[1:]])
        blocked = all(c.blocked for _, c in failed)
        await asyncio.to_thread(cache.record_failure, url, reason, blocked=blocked)
        return "blocked" if blocked else "failed"
    except Exception:
        logger.error(f"Error crawling {url}", exc_info=True)
        return "error"


async def _store_page(url: str, cache: CacheFileSys, pdf_parser: PDFParser,
                      browser_manager: BatchBrowserManager, logger: Logger) -> Optional[Capture]:
    """Store the PDF that ``url`` serves, or else its capture in the browser.

    The page is stored under ``url``, with the URL it was served at after
    redirects recorded as its final URL (see :meth:`CacheFileSys.put_web`),
    so that a lookup of either URL finds it.  Returns ``None`` when the page
    was stored, and the failed :class:`Capture` otherwise.
    """
    logger.info(f"Crawling {url}")
    if await is_pdf(url):
        await asyncio.sleep(0.2 * random.random())
        pdf_bytes, final_url = await pdf_parser.fetch_with_final_url(url)
        if pdf_bytes is not None:
            await asyncio.to_thread(cache.put_pdf, url, pdf_bytes, final_url)
            return None
        logger.info(f"{url} did not return a PDF; loading it in the browser")
    capture = await browser_manager.capture(url, logger)
    if capture.ok:
        await asyncio.to_thread(cache.put_web, url, capture.text, capture.screenshot_b64, capture.final_url)
        return None
    logger.warning(f"Could not capture {url}: {capture.error}")
    return capture


@dataclass
class TaskCrawl:
    """What a crawl did with one task: how many pages its answers cite, and how many URLs ended in each outcome."""

    task_id: str
    urls: int = 0
    outcomes: Counter = field(default_factory=Counter)
    error: Optional[str] = None  # why the task was not crawled: its answers or its cache could not be read


async def cache_answers(
        agent: str,
        task_ids: Sequence[str],
        *,
        answers_root: Path,
        cache_root: Path,
        browser: BatchBrowserManager,
        logger: Logger,
        retry_failed: bool = False,
        show_progress: bool = True,
        max_concurrent_urls: int = 16,
) -> List[TaskCrawl]:
    """Capture the pages that ``agent``'s answers to ``task_ids`` cite, all through ``browser``.

    URLs of every task are queued together and processed ``max_concurrent_urls``
    at a time, which bounds the PDF checks and downloads; the browser's page
    limit bounds the captures among them, so ``max_concurrent_urls`` should
    exceed it to keep the browser busy.  After the pass over all URLs, the URLs
    that failed in this crawl for a reason other than a refusal are retried
    once: such failures are often transient (a slow, overloaded, or
    rate-limiting site), while a refusal needs a person with a browser.

    With ``retry_failed``, the failure records of each task's cache are crawled
    too, also those whose URLs the answers do not contain in a form that
    :func:`cited_pages` finds: evaluation records failures for the URLs it
    captures live.

    A task whose answers cannot be read or whose cache cannot be opened (an
    unreadable ``index.json``, ``failures.json``, or ``redirects.json``) gets an
    ``error`` in its report; the other tasks are crawled as usual.
    """
    reports = {task_id: TaskCrawl(task_id) for task_id in task_ids}
    caches: Dict[str, CacheFileSys] = {}
    pages: Dict[str, Dict[str, List[str]]] = {}
    for task_id in task_ids:
        cache_dir = cache_root / agent / task_id
        try:
            cited = cited_pages(answers_root, agent, task_id)
            if cited or (retry_failed and cache_dir.is_dir()):
                caches[task_id] = CacheFileSys(str(cache_dir))
        except Exception as exc:
            logger.error(f"[{agent}/{task_id}] Not crawled", exc_info=True)
            reports[task_id].error = f"Not crawled: {type(exc).__name__}: {exc}"
            continue
        logger.info(f"[{agent}/{task_id}] The answers cite {len(cited)} pages")
        reports[task_id].urls = len(cited)
        pages[task_id] = cited

    pdf_parser = PDFParser()
    outcomes: Dict[Tuple[str, str], str] = {}
    url_slots = asyncio.Semaphore(max_concurrent_urls)

    async def crawl_all(jobs: List[Tuple[str, str]], retry: bool, desc: str) -> None:
        with tqdm(total=len(jobs), desc=desc, unit="url", ncols=80, disable=not show_progress) as bar:
            async def crawl(job: Tuple[str, str]) -> None:
                task_id, url = job
                async with url_slots:
                    outcomes[job] = await crawl_one_page(url, caches[task_id], pdf_parser, browser, logger,
                                                         retry_failed=retry, variants=pages[task_id].get(url, ()))
                bar.update(1)

            await asyncio.gather(*(crawl(job) for job in jobs))

    jobs = [(task_id, url) for task_id, cited in pages.items() for url in cited]
    if retry_failed:
        for task_id, cache in caches.items():
            cited = {page_form(url) for url in pages[task_id]}
            others = [url for url in cache.failures(ignore_case=False) if page_form(url) not in cited]
            if others:
                logger.info(f"[{agent}/{task_id}] Also retrying {len(others)} failed URLs that evaluation recorded")
                jobs += [(task_id, url) for url in others]
    await crawl_all(jobs, retry_failed, "Crawling")
    transient = [job for job, outcome in outcomes.items() if outcome == "failed"]
    if transient:
        logger.info(f"Retrying {len(transient)} URLs whose capture failed in this crawl")
        await crawl_all(transient, True, "Retrying")

    for (task_id, _), outcome in outcomes.items():
        reports[task_id].outcomes[outcome] += 1
    return [reports[task_id] for task_id in task_ids]
