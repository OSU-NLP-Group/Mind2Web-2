"""Capture the pages that an agent's answers cite, so that evaluation reads them from disk.

:func:`cited_pages` finds the pages a task's answers cite, :func:`capture_page`
stores one page in the task's cache
(:class:`~mind2web2.utils.cache_filesys.CacheFileSys`) or records why that
failed, and :func:`cache_answers` does this for the tasks of an agent.
"""
from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass, field
from logging import Logger
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from tqdm import tqdm

from .api_tools.tool_pdf import download_pdf, is_pdf
from .submission import list_answer_files
from .utils.cache_filesys import CacheFileSys, Entry
from .utils.page_info_retrieval import BatchBrowserManager
from .utils.url_tools import page_key, regex_find_urls, web_url

#: What can become of a cited page: it was in the cache, it was left out because its capture had failed
#: before, it was stored, its capture failed, the site refused the browser, or an unexpected error occurred.
OUTCOMES = ("cached", "skipped", "stored", "failed", "blocked", "error")


def cited_pages(answers_root: Path, agent: str, task_id: str) -> List[List[str]]:
    """The pages that a task's answers cite, each as the spellings of its URL that they use, the best one first.

    ``https`` spellings come before others, and shorter ones before longer ones.
    A URL that :func:`~mind2web2.utils.url_tools.regex_find_urls` misses, such as
    one split across lines, is captured when the evaluation needs it.  URLs that
    :func:`~mind2web2.utils.url_tools.web_url` refuses, such as those with a
    password, are left out, since evaluation does not open them either.
    """
    pages: Dict[str, List[str]] = {}
    for answer in list_answer_files(answers_root / agent / task_id):
        for found in regex_find_urls(answer.path.read_text(encoding="utf-8")):
            try:
                url = web_url(found)
            except ValueError:
                continue
            spellings = pages.setdefault(page_key(url), [])
            if url not in spellings:
                spellings.append(url)
    return [sorted(spellings, key=lambda url: (not url.startswith("https://"), len(url), url))
            for spellings in pages.values()]


async def capture_page(urls: Sequence[str], cache: CacheFileSys, browser: BatchBrowserManager,
                       logger: Logger) -> Entry:
    """Capture a page and store it, or the reason why that failed; returns its cache entry.

    ``urls`` are spellings of the page's URL, tried in order until one can be
    captured.  A PDF is downloaded, and anything else is loaded in ``browser``.
    The page counts as refused by the site only if every spelling was.
    """
    failures = []
    for url in urls:
        logger.info(f"Capturing {url}")
        if await is_pdf(url) and (downloaded := await download_pdf(url)) is not None:
            return await asyncio.to_thread(cache.put_pdf, url, *downloaded)
        capture = await browser.capture(url, logger)
        if capture.ok:
            return await asyncio.to_thread(cache.put_web, url, capture.text, capture.screenshot_b64, capture.final_url)
        logger.warning(f"Could not capture {url}: {capture.error}")
        failures.append(capture)
    reason = "; ".join([failures[0].error, *(f"{url}: {failure.error}" for url, failure in zip(urls[1:], failures[1:]))])
    blocked = all(failure.blocked for failure in failures)
    return await asyncio.to_thread(cache.record_failure, urls[0], reason, blocked=blocked)


@dataclass
class TaskCrawl:
    """What a crawl did with one task: how many pages it was to have, and how many ended in each outcome."""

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

    The pages listed as pending in a task's cache are captured too, and with
    ``retry_failed`` those whose capture failed before, also if no answer cites
    them in a form that is found: evaluation records failures for the pages it
    captures itself.

    ``max_concurrent_urls`` pages are processed at once.  This bounds the PDF
    checks and downloads, while the browser limits the pages it has open, so it
    should exceed that limit to keep the browser busy.  At the end, the pages
    whose capture failed in this crawl for another reason than a refusal are
    tried once more, since such failures are often transient.
    """
    reports = {task_id: TaskCrawl(task_id) for task_id in task_ids}
    jobs = []
    for task_id, report in reports.items():
        try:
            pages = cited_pages(answers_root, agent, task_id)
            cache = CacheFileSys(cache_root / agent / task_id)
        except Exception as exc:
            logger.error(f"[{agent}/{task_id}] Not crawled", exc_info=True)
            report.error = f"Not crawled: {type(exc).__name__}: {exc}"
            continue
        cited = {page_key(spellings[0]) for spellings in pages}
        listed = ("pending", "failed") if retry_failed else ("pending",)
        others = [[entry.url] for entry in cache.entries()
                  if entry.type in listed and page_key(entry.url) not in cited]
        logger.info(f"[{agent}/{task_id}] The answers cite {len(pages)} pages, and the cache lists {len(others)} more")
        report.urls = len(pages) + len(others)
        jobs += [(report, cache, urls) for urls in pages + others]

    outcomes: Dict[int, str] = {}  # by index in jobs
    slots = asyncio.Semaphore(max_concurrent_urls)

    async def crawl(cache: CacheFileSys, urls: List[str], retry: bool) -> str:
        entry = cache.lookup(urls[0])
        if entry is not None and entry.stored:
            return "cached"
        if entry is not None and not retry:
            return "skipped"
        entry = await capture_page(urls, cache, browser, logger)
        return "stored" if entry.stored else "blocked" if entry.blocked else "failed"

    async def crawl_all(numbers: Sequence[int], retry: bool, description: str) -> None:
        with tqdm(total=len(numbers), desc=description, unit="url", ncols=80, disable=not show_progress) as bar:
            async def crawl_one(number: int) -> None:
                _, cache, urls = jobs[number]
                async with slots:
                    try:
                        outcomes[number] = await crawl(cache, urls, retry)
                    except Exception:
                        logger.error(f"Error crawling {urls[0]}", exc_info=True)
                        outcomes[number] = "error"
                bar.update(1)

            await asyncio.gather(*map(crawl_one, numbers))

    await crawl_all(range(len(jobs)), retry_failed, "Crawling")
    if transient := [number for number, outcome in outcomes.items() if outcome == "failed"]:
        logger.info(f"Trying {len(transient)} pages again whose capture failed")
        await crawl_all(transient, True, "Retrying")
    for number, outcome in outcomes.items():
        jobs[number][0].outcomes[outcome] += 1
    return list(reports.values())
