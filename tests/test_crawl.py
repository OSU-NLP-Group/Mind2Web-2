"""URL discovery for the crawl, and the ``mind2web2 cache`` command.

Pages come from a local server, and the browser is replaced by a stub.
"""
from __future__ import annotations

import asyncio
import base64
import io
import logging
import re
from urllib.parse import urlsplit

import pytest
from PIL import Image

from local_site import LocalSite, Route
from mind2web2 import cli, crawl
from mind2web2.cli import cache as cache_command
from mind2web2.crawl import cited_pages
from mind2web2.utils.cache_filesys import CacheFileSys, Entry
from mind2web2.utils.page_info_retrieval import Capture

LOGGER = logging.getLogger("test")


def write_answers(tmp_path, texts: list[str]) -> None:
    task_dir = tmp_path / "answers" / "agent" / "task"
    task_dir.mkdir(parents=True, exist_ok=True)
    for k, text in enumerate(texts, 1):
        (task_dir / f"answer_{k}.md").write_text(text)


# ------------------------------------------------------------------ URL discovery

def test_the_cited_pages_are_merged_across_the_answers_with_the_best_spelling_first(tmp_path):
    write_answers(tmp_path, [
        "https://b.org/2 and http://www.a.com/1/, https://www.a.com/1?utm_source=chatgpt.com",
        "a.com/1 again, https://a.com/1#top, and http://a.com/1. Letter case can select another page: https://a.com/P/1",
        "Not web pages: http://user:password@a.com/2, http://[::1]/3"])
    (tmp_path / "answers" / "agent" / "task" / "notes.md").write_text("https://not-an-answer.com/1")
    assert cited_pages(tmp_path / "answers", "agent", "task") == [
        ["https://b.org/2"],
        ["https://a.com/1", "https://a.com/1#top", "https://www.a.com/1", "http://a.com/1", "http://www.a.com/1/"],
        ["https://a.com/P/1"],
    ]
    assert cited_pages(tmp_path / "answers", "agent", "no_such_task") == []


def test_a_crawl_processes_a_bounded_number_of_urls_at_a_time(tmp_path, monkeypatch):
    active = peak = 0

    async def capture_page(urls, cache, browser, logger):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return Entry(urls[0], "web", file="x")

    monkeypatch.setattr(crawl, "capture_page", capture_page)
    write_answers(tmp_path, [" ".join(f"https://example.com/{i}" for i in range(20))])
    [report] = asyncio.run(crawl.cache_answers(
        "agent", ["task"], answers_root=tmp_path / "answers", cache_root=tmp_path / "cache", browser=None,
        logger=LOGGER, show_progress=False, max_concurrent_urls=3))
    assert (report.urls, report.outcomes["stored"], peak) == (20, 20, 3)


# ------------------------------------------------------------------ spellings of one page

class CaseSensitiveSite:
    """Stands in for ``BatchBrowserManager`` on servers with case-sensitive paths.

    Serves ``pages`` by exact URL and a captured 404 page for any other URL;
    hosts in ``unresolvable`` do not resolve, and hosts in ``refusing``
    refuse the browser.
    """

    def __init__(self, pages: dict[str, str], unresolvable: tuple[str, ...] = (), refusing: tuple[str, ...] = ()):
        self.pages = pages
        self.unresolvable = unresolvable
        self.refusing = refusing
        self.urls: list[str] = []

    async def capture(self, url, logger):
        self.urls.append(url)
        host = urlsplit(url).hostname
        if host in self.unresolvable:
            return Capture(error="navigation failed: net::ERR_NAME_NOT_RESOLVED")
        if host in self.refusing:
            return Capture(error="blocked: HTTP 403", blocked=True, status=403)
        return Capture(screenshot_b64=png_b64(), text=self.pages.get(url, "404 Not Found"))


async def not_a_pdf(url, *args, **kwargs):
    return False


def crawl_task(tmp_path, monkeypatch, browser, retry_failed: bool = False) -> crawl.TaskCrawl:
    monkeypatch.setattr(crawl, "is_pdf", not_a_pdf)
    [report] = asyncio.run(crawl.cache_answers(
        "agent", ["task"], answers_root=tmp_path / "answers", cache_root=tmp_path / "cache", browser=browser,
        logger=LOGGER, show_progress=False, retry_failed=retry_failed))
    return report


def task_cache(tmp_path) -> CacheFileSys:
    return CacheFileSys(tmp_path / "cache" / "agent" / "task")


def served(tmp_path, url: str) -> str:
    """What evaluation reads from the task's cache for ``url``: the page text, or why the page is unavailable."""
    cache = task_cache(tmp_path)
    entry = cache.lookup(url)
    return "not cached" if entry is None else cache.text(entry) if entry.stored else f"unavailable: {entry.reason}"


REAL, BROKEN = "https://www.docs.test/Docs/Page", "https://docs.test/docs/page"  # differ in letter case


def test_pages_whose_urls_differ_in_letter_case_are_crawled_separately(tmp_path, monkeypatch):
    site = CaseSensitiveSite({REAL: "The documentation page"})
    write_answers(tmp_path, [f"Source: {BROKEN}"])
    crawl_task(tmp_path, monkeypatch, site)
    write_answers(tmp_path, [f"Source: {BROKEN}", f"Source: {REAL}"])  # an answer added after the first crawl
    report = crawl_task(tmp_path, monkeypatch, site)
    assert (report.urls, dict(report.outcomes)) == (2, {"cached": 1, "stored": 1})
    assert (served(tmp_path, REAL), served(tmp_path, BROKEN)) == ("The documentation page", "404 Not Found")


WITH_WWW, BARE = "https://www.site.test/Docs/Page", "https://site.test/Docs/Page"


def test_when_a_capture_fails_the_other_spellings_of_the_page_are_tried(tmp_path, monkeypatch):
    site = CaseSensitiveSite({WITH_WWW: "The documentation page"}, unresolvable=("site.test",))
    write_answers(tmp_path, [f"Source: {WITH_WWW}", f"Source: {BARE}"])
    report = crawl_task(tmp_path, monkeypatch, site)
    assert (report.urls, dict(report.outcomes), site.urls) == (1, {"stored": 1}, [BARE, WITH_WWW])
    assert (served(tmp_path, WITH_WWW), served(tmp_path, BARE)) == ("The documentation page",) * 2


def test_a_page_none_of_whose_spellings_can_be_captured_gets_one_failure_record(tmp_path, monkeypatch):
    site = CaseSensitiveSite({}, unresolvable=("site.test",), refusing=("www.site.test",))
    write_answers(tmp_path, [f"Source: {WITH_WWW}", f"Source: {BARE}"])
    report = crawl_task(tmp_path, monkeypatch, site)
    assert (dict(report.outcomes), site.urls) == ({"failed": 1}, [BARE, WITH_WWW] * 2)  # retried once: not all refused
    [entry] = task_cache(tmp_path).entries()
    assert (entry.url, entry.reason, entry.blocked, entry.attempts) == (
        BARE, f"navigation failed: net::ERR_NAME_NOT_RESOLVED; {WITH_WWW}: blocked: HTTP 403", False, 2)

    site = CaseSensitiveSite({}, refusing=("site.test", "www.site.test"))
    assert dict(crawl_task(tmp_path, monkeypatch, site).outcomes) == {"skipped": 1}
    report = crawl_task(tmp_path, monkeypatch, site, retry_failed=True)
    assert (dict(report.outcomes), site.urls) == ({"blocked": 1}, [BARE, WITH_WWW])  # every spelling refused
    assert task_cache(tmp_path).lookup(BARE).blocked


def test_the_crawl_captures_the_pages_that_only_the_cache_lists(tmp_path, monkeypatch):
    """The Cache Manager adds pages as pending, and evaluation records failures for the pages it captures live."""
    cited, asked_for, failed = (f"https://docs.test/{name}" for name in ("cited", "Asked-For", "Seen-In-Evaluation"))
    write_answers(tmp_path, [f"Source: {cited}"])
    cache = task_cache(tmp_path)
    cache.set_pending(asked_for)
    cache.record_failure(cited, "HTTP 503")
    cache.record_failure(failed, "navigation failed: no response within 30s")
    site = CaseSensitiveSite({url: f"Page {url}" for url in (cited, asked_for, failed)})

    report = crawl_task(tmp_path, monkeypatch, site)
    assert (report.urls, dict(report.outcomes), site.urls) == (2, {"skipped": 1, "stored": 1}, [asked_for])
    write_answers(tmp_path, ["No sources."])  # a task whose answers cite nothing still has its failures retried
    report = crawl_task(tmp_path, monkeypatch, site, retry_failed=True)
    assert (report.urls, dict(report.outcomes), sorted(site.urls[1:])) == (2, {"stored": 2}, sorted([cited, failed]))
    assert served(tmp_path, failed) == f"Page {failed}"


def test_a_task_that_cannot_be_read_does_not_stop_the_others(tmp_path, monkeypatch):
    for task_id in ("broken_index", "broken_answer", "fine"):
        answer = tmp_path / "answers" / "agent" / task_id / "answer_1.md"
        answer.parent.mkdir(parents=True)
        answer.write_text(f"Source: https://{task_id.replace('_', '-')}.test/page")
    (tmp_path / "cache" / "agent" / "broken_index").mkdir(parents=True)
    (tmp_path / "cache" / "agent" / "broken_index" / "index.json").write_text('{"https://a.c')  # truncated
    (tmp_path / "answers" / "agent" / "broken_answer" / "answer_1.md").write_bytes(b"\xff\xfe not UTF-8")

    site = CaseSensitiveSite({"https://fine.test/page": "A page"})
    monkeypatch.setattr(crawl, "is_pdf", not_a_pdf)
    reports = asyncio.run(crawl.cache_answers(
        "agent", ["broken_index", "broken_answer", "fine"], answers_root=tmp_path / "answers",
        cache_root=tmp_path / "cache", browser=site, logger=LOGGER, show_progress=False))
    by_task = {r.task_id: r for r in reports}
    assert by_task["broken_index"].error.startswith("Not crawled: ValueError: Cannot read")
    assert by_task["broken_answer"].error.startswith("Not crawled: UnicodeDecodeError")
    assert (by_task["fine"].error, dict(by_task["fine"].outcomes)) == (None, {"stored": 1})


# ------------------------------------------------------------------ the cache command

def png_b64() -> str:
    buffer = io.BytesIO()
    Image.new("RGB", (40, 30), (0, 128, 255)).save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode()


class StubBrowser:
    """Stands in for ``BatchBrowserManager``: refuses "/forbidden", raises on "/boom", captures the rest."""

    instances: list["StubBrowser"] = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.urls: list[str] = []
        self.stopped = 0
        StubBrowser.instances.append(self)

    async def capture(self, url, logger):
        self.urls.append(url)
        if url.endswith("/forbidden"):
            return Capture(error="blocked: HTTP 403", blocked=True, status=403)
        if url.endswith("/boom"):
            raise RuntimeError("unexpected")
        return Capture(screenshot_b64=png_b64(), text=f"Page at {url}")

    async def stop(self):
        self.stopped += 1


def run_cache(tmp_path, *options: str) -> int:
    return cli.main(["cache", "agent", "--answers-dir", str(tmp_path / "answers"),
                     "--cache-dir", str(tmp_path / "cache"), *options])


def task_row(out: str) -> list[int]:
    """The URL count and the outcome counts (cached, skipped, stored, failed, blocked, error) of the task."""
    [row] = re.findall(r"^task +([\d ]+)$", out, re.M)
    return [int(n) for n in row.split()]


def test_cache_command_stores_pages_and_reports_outcomes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cache_command, "BatchBrowserManager", StubBrowser)
    with LocalSite({"/article": Route(body=b"<html><body>An article</body></html>")}) as site:
        article, forbidden = site.url("/article"), site.url("/forbidden")
        write_answers(tmp_path, [f"See {article} and {forbidden}."])

        assert run_cache(tmp_path, "--max-pages", "2") == 0
        out = capsys.readouterr().out
        assert task_row(out) == [2, 0, 0, 1, 0, 1, 0]
        assert "1 URLs could not be captured" in out
        browser = StubBrowser.instances[-1]
        assert (browser.kwargs["max_concurrent_pages"], browser.kwargs["headless"], browser.stopped) == (2, False, 1)

        assert run_cache(tmp_path) == 0  # a second crawl reuses the cache and the failure record
        assert task_row(capsys.readouterr().out) == [2, 1, 1, 0, 0, 0, 0]
        assert StubBrowser.instances[-1].urls == []

    cache = task_cache(tmp_path)
    assert (cache.lookup(article).type, cache.lookup(forbidden).reason) == ("web", "blocked: HTTP 403")


def test_cache_command_exit_status(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cache_command, "BatchBrowserManager", StubBrowser)
    with LocalSite({}) as site:
        write_answers(tmp_path, [f"See {site.url('/boom')}."])
        assert run_cache(tmp_path) == 1  # a URL raised an unexpected error
    assert task_row(capsys.readouterr().out) == [1, 0, 0, 0, 0, 0, 1]

    assert run_cache(tmp_path, "--task", "other") == 1  # no answers for the task
    assert run_cache(tmp_path, "--task-list", str(tmp_path / "missing.csv")) == 1
    assert "Cannot read the task list" in capsys.readouterr().err


@pytest.mark.parametrize("option", ["--max-pages", "--attempts"])
@pytest.mark.parametrize("value", ["0", "-1"])
def test_cache_command_counts_must_be_at_least_1(option, value, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.build_parser().parse_args(["cache", "agent", option, value])
    assert exc.value.code == 2 and "must be at least 1" in capsys.readouterr().err


@pytest.mark.parametrize("value", ["0", "-5", "nan", "inf", "soon"])
def test_cache_command_page_timeout_must_be_positive_seconds(value, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.build_parser().parse_args(["cache", "agent", "--page-timeout", value])
    assert exc.value.code == 2 and "--page-timeout" in capsys.readouterr().err
    assert cli.build_parser().parse_args(["cache", "agent", "--page-timeout", "2.5"]).page_timeout == 2.5


def test_cache_command_skips_tasks_without_answer_files(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cache_command, "BatchBrowserManager", StubBrowser)
    old_layout = tmp_path / "answers" / "agent" / "old_layout"
    (old_layout / "run1").mkdir(parents=True)
    (old_layout / "answer1.md").write_text("https://a.example/1")
    (old_layout / "run1" / "answer.md").write_text("https://a.example/2")

    assert run_cache(tmp_path) == 1  # no selected task has answers
    assert "No answer_<k>.md files found" in capsys.readouterr().err
    with LocalSite({"/article": Route(body=b"<html><body>An article</body></html>")}) as site:
        write_answers(tmp_path, [f"See {site.url('/article')}."])
        assert run_cache(tmp_path) == 0
    out = capsys.readouterr().out
    assert "Skipping 1 tasks that have no answer_<k>.md files" in out and "\nold_layout " not in out
    assert task_row(out) == [1, 0, 0, 1, 0, 0, 0]
