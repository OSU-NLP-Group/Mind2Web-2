"""Failures of the evaluation environment, and settings outside the eval script, never change a saved score.

A browser that cannot be launched or a page cache that cannot be read or
written says nothing about the answer, so the answer is left unscored instead
of failing a check.  The pinned evaluation date is part of what a saved result
was scored under.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from mind2web2 import pages, results
from mind2web2.llm_client import JudgeUsage
from mind2web2.pages import HarnessError, browser_for_run, shared_browser
from mind2web2.utils.cache_filesys import CacheFileSys, CacheIndexError

from judging import page_cache, page_loader
from offline_eval import SyntheticCache
from test_judge_failures import TWO_SOURCES, JudgedClient, answer_log, evaluate, saved_results, toy_script


def _unreadable_page(self, url, get_screenshot=True):
    raise OSError(28, "No space left on device")


def _unreadable_failures(self, url):
    raise CacheIndexError("failures.json", "not a JSON object")


@pytest.mark.parametrize("swallow_errors", [False, True], ids=["propagated", "caught_by_the_script"])
@pytest.mark.parametrize("broken", ["page_read", "failure_index"])
def test_a_page_cache_that_cannot_be_read_leaves_the_answer_unscored(tmp_path, monkeypatch, broken, swallow_errors):
    if broken == "page_read":
        monkeypatch.setattr(SyntheticCache, "get_web", _unreadable_page)
    else:
        monkeypatch.setattr(SyntheticCache, "has", lambda self, url: None)
        monkeypatch.setattr(SyntheticCache, "failure", _unreadable_failures)
    evaluated, results_root = evaluate(tmp_path, monkeypatch, JudgedClient(), toy_script(TWO_SOURCES, swallow_errors))
    assert evaluated == []
    assert saved_results(results_root) == []
    log = answer_log(results_root)
    assert "failed because of the evaluation environment: " + (
        "OSError" if broken == "page_read" else "CacheIndexError") in log
    if swallow_errors:  # the script carried on, so eval_runner's check of the result caught it
        assert "page load(s) failed because of the evaluation environment" in log


class UnlaunchableBrowser:
    """A browser whose executable is missing: every capture fails before a page is opened."""

    instances: list["UnlaunchableBrowser"] = []

    def __init__(self, **kwargs):
        self.captures = 0
        self.stopped = False
        UnlaunchableBrowser.instances.append(self)

    async def capture(self, url, logger, wait_until="load"):
        self.captures += 1
        raise RuntimeError("Executable doesn't exist at /ms-playwright/chromium")

    async def stop(self):
        self.stopped = True


async def _not_a_pdf(url):
    return False


@pytest.fixture
def unlaunchable_browser(monkeypatch):
    """Every browser created is an :class:`UnlaunchableBrowser`."""
    UnlaunchableBrowser.instances.clear()
    monkeypatch.setattr(pages, "BatchBrowserManager", UnlaunchableBrowser)
    monkeypatch.setattr(pages, "is_pdf", _not_a_pdf)


def test_a_browser_that_cannot_be_launched_leaves_the_answer_unscored(tmp_path, monkeypatch, unlaunchable_browser):
    monkeypatch.setattr(SyntheticCache, "has", lambda self, url: None)  # nothing cached: captured live
    evaluated, results_root = evaluate(tmp_path, monkeypatch, JudgedClient(), toy_script(TWO_SOURCES, False))
    assert evaluated == []
    assert saved_results(results_root) == []
    assert "failed because of the evaluation environment: RuntimeError: Executable doesn't exist" in answer_log(results_root)
    # evaluate_task shared one browser for the task and stopped it
    [browser] = UnlaunchableBrowser.instances
    assert browser.captures >= 1 and browser.stopped


def test_after_one_harness_failure_the_answer_loads_no_more_pages(tmp_path, unlaunchable_browser):
    loader = page_loader(CacheFileSys(str(tmp_path)))
    for _ in range(2):
        with pytest.raises(HarnessError):
            asyncio.run(loader.load("https://example.com/missing"))
    assert loader.browser.captures == 1
    assert loader.usage.harness_failures == 1


def test_browser_for_run_uses_the_shared_browser_when_there_is_one(unlaunchable_browser):
    shared = UnlaunchableBrowser()

    async def run():
        with shared_browser(shared):
            async with browser_for_run():
                return pages._shared_browser.get()

    assert asyncio.run(run()) is shared
    assert UnlaunchableBrowser.instances == [shared] and not shared.stopped  # its creator stops it


def test_a_url_that_cannot_be_parsed_is_an_unavailable_page(tmp_path):
    loader = page_loader(page_cache(tmp_path))
    assert asyncio.run(loader.load("https://example.com]/page")) is None
    assert loader.usage == JudgeUsage()  # not a harness failure


def test_a_result_is_reused_only_under_the_same_pinned_evaluation_date(tmp_path, monkeypatch):
    script = toy_script(None, swallow_errors=False)
    monkeypatch.delenv(results.EVAL_DATE_VARIABLE, raising=False)
    evaluate(tmp_path, monkeypatch, JudgedClient(), script)
    [first] = saved_results(tmp_path / "eval_results")
    assert json.loads(first.read_text())["eval_date"] is None

    monkeypatch.setenv(results.EVAL_DATE_VARIABLE, "2025-05-01")
    client = JudgedClient()
    evaluate(tmp_path, monkeypatch, client, script)
    assert client.calls > 0  # evaluated again
    [second] = saved_results(tmp_path / "eval_results")
    assert json.loads(second.read_text())["eval_date"] == "2025-05-01"

    client = JudgedClient()
    evaluate(tmp_path, monkeypatch, client, script)
    assert client.calls == 0  # reused
