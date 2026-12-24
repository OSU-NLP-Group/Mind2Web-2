"""Captures in a browser window, against a local site; the tests do in it what a person would."""
from __future__ import annotations

import asyncio
import logging

import pytest

from judging import pdf_bytes
from local_site import LocalSite, Route
from mind2web2 import capture_window
from mind2web2.capture_window import FAILED, LOADING, QUEUED, SKIPPED, STORED, WAITING, CaptureWindow, Job, WindowError
from mind2web2.utils import page_info_retrieval

ARTICLE = b"<title>Article</title><h1>Mind2Web 2</h1>" + b"<p>Agentic search systems are evaluated with rubric trees.</p>" * 80
PDF = pdf_bytes("Findings of the paper")


def guarded(content: Route) -> Route:
    """A page that shows a check until its button is pressed, which holds for every page of the site."""
    def respond(handler) -> Route:
        if "passed=1" in (handler.headers.get("Cookie") or ""):
            return content
        return Route(403, b"<title>Are you a robot?</title><button onclick=\"document.cookie = 'passed=1; path=/'; "
                          b"location.reload()\">I am a person</button>")
    return Route(respond=respond)


ROUTES = {
    "/article": Route(body=ARTICLE),
    "/guarded": guarded(Route(body=ARTICLE)),
    "/guarded-too": guarded(Route(body=ARTICLE)),
    "/guarded-paper": guarded(Route(body=PDF, headers={"Content-Type": "application/pdf"})),
    "/paper": Route(body=PDF, headers={"Content-Type": "application/pdf"}),
    "/tabs": Route(body=b"<title>Tabs</title><p id=text>Overview</p><button onclick=\"text.textContent = 'Details'\">"
                        b"Details</button>"),
    "/missing": Route(404),
}


class Run:
    """A window with its jobs, what was stored, and the states that each job went through."""

    def __init__(self, site: LocalSite, **options):
        self.site = site
        self.stored = {}
        self.states = {}
        self.window = CaptureWindow(self.store, logging.getLogger("test"), self.changed, headless=True,
                                    channels=("chromium",), **options)

    async def store(self, job, capture):
        self.stored[job.task_id] = capture

    def changed(self, job):
        states = self.states.setdefault(job.task_id, [])
        if states[-1:] != [job.state]:
            states.append(job.state)

    def job(self, path: str, **options) -> Job:
        return Job(path, self.site.url(path), **options)


@pytest.fixture
def run_in_window(chromium, tmp_path, monkeypatch):
    """Runs ``steps(run)`` with a window for a local site, and returns the :class:`Run` afterwards."""
    monkeypatch.setenv(capture_window.PROFILE_VARIABLE, str(tmp_path / "profile"))
    for name in ("TEXT_SECONDS", "IMAGE_SECONDS"):  # what the local pages show, they show at once
        monkeypatch.setattr(page_info_retrieval, name, 0.5)

    def run_steps(steps, **options) -> Run:
        async def main(site):
            run = Run(site, **options)
            try:
                async with asyncio.timeout(60):
                    await steps(run)
            finally:
                await run.window.close()
            return run
        with LocalSite(ROUTES) as site:
            return asyncio.run(main(site))
    return run_steps


async def until(condition) -> None:
    while not condition():
        await asyncio.sleep(0.05)


def test_pages_are_captured_by_themselves(run_in_window):
    async def steps(run):
        await run.window.add([run.job("/article"), run.job("/paper"), run.job("/missing")])
        await run.window.finish()

    run = run_in_window(steps)
    assert run.states == {"/article": [QUEUED, LOADING, STORED], "/paper": [QUEUED, LOADING, STORED],
                          "/missing": [QUEUED, LOADING, FAILED]}
    article = run.stored["/article"]
    assert "Agentic search systems" in article.text and article.screenshot and article.final_url.endswith("/article")
    assert run.stored["/paper"].pdf == PDF
    assert run.stored["/missing"].error == "HTTP 404"


def test_a_check_that_a_person_passes_counts_for_the_other_pages_of_the_site(run_in_window):
    async def steps(run):
        first, second, paper = jobs = [run.job("/guarded"), run.job("/guarded-too"), run.job("/guarded-paper")]
        await run.window.add(jobs)
        await until(lambda: first.state == WAITING)
        assert (first.message, second.state, paper.state) == ("The site refused the browser: HTTP 403", QUEUED, QUEUED)
        await first.tab.page.click("button")
        await run.window.finish()

    run = run_in_window(steps)
    assert run.states == {"/guarded": [QUEUED, LOADING, WAITING, LOADING, STORED],
                          "/guarded-too": [QUEUED, LOADING, STORED], "/guarded-paper": [QUEUED, LOADING, STORED]}
    assert "Agentic search systems" in run.stored["/guarded"].text and run.stored["/guarded-paper"].pdf == PDF


def test_a_person_decides_when_a_page_is_captured(run_in_window):
    async def steps(run):
        by_hand, as_it_is = run.job("/tabs", by_hand=True), run.job("/guarded")
        await run.window.add([by_hand])
        await until(lambda: by_hand.state == WAITING)
        await by_hand.tab.page.click("button")
        await asyncio.sleep(1.5)
        assert by_hand.state == WAITING  # although nothing seems wrong with the page
        run.window.confirm(by_hand)
        await run.window.finish()
        await run.window.add([as_it_is])
        await until(lambda: as_it_is.state == WAITING)
        run.window.confirm(as_it_is)
        await run.window.finish()

    run = run_in_window(steps)
    assert run.stored["/tabs"].text.split() == ["Details", "Details"]
    assert run.stored["/guarded"].ok and "I am a person" in run.stored["/guarded"].text


def test_a_pdf_behind_a_check_is_captured(run_in_window):
    async def steps(run):
        await run.window.add([paper := run.job("/guarded-paper")])
        await until(lambda: paper.state == WAITING)
        await paper.tab.page.click("button")
        await run.window.finish()

    assert run_in_window(steps).stored["/guarded-paper"].pdf == PDF


def test_a_person_can_leave_pages_out(run_in_window):
    async def steps(run):
        closed, skipped, queued = jobs = [run.job("/guarded"), run.job("/guarded-too"), run.job("/guarded-paper")]
        await run.window.add(jobs)
        await until(lambda: closed.state == WAITING)
        await closed.tab.page.close()
        await until(lambda: WAITING in (skipped.state, queued.state))
        await run.window.skip([skipped, queued])
        await run.window.finish()

    run = run_in_window(steps)
    assert {states[-1] for states in run.states.values()} == {SKIPPED} and run.stored == {}


def test_closing_the_window_leaves_out_what_is_not_over(run_in_window):
    async def steps(run):
        await run.window.add([first := run.job("/guarded"), run.job("/guarded-too")])
        await until(lambda: first.state == WAITING)
        for page in list(first.tab.page.context.pages):
            await page.close()
        await run.window.finish()

    run = run_in_window(steps)
    assert [states[-1] for states in run.states.values()] == [SKIPPED, SKIPPED] and run.stored == {}


def test_a_page_that_nobody_helps_with_fails_after_a_while(run_in_window):
    async def steps(run):
        await run.window.add([run.job("/guarded")])
        await run.window.finish()

    capture = run_in_window(steps, patience=1).stored["/guarded"]
    assert (capture.error, capture.blocked) == ("blocked: HTTP 403", True)


def test_a_window_that_cannot_be_opened_is_an_error(run_in_window):
    async def steps(run):
        await run.window.add([run.job("/tabs", by_hand=True)])
        other = Run(run.site)
        with pytest.raises(WindowError, match="already open"):
            await other.window.add([other.job("/article")])
        assert other.window.jobs == []

    run_in_window(steps)
