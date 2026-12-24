"""Captures in a browser window, against a local site; the tests do in it what a person would."""
from __future__ import annotations

import asyncio
import json
import logging

import pytest

from judging import pdf_bytes
from local_site import LocalSite, Route
from mind2web2 import capture_window
from mind2web2.capture_window import FAILED, LOADING, QUEUED, SKIPPED, STORED, WAITING, CaptureWindow, Job, WindowError
from mind2web2.utils import page_info_retrieval

ARTICLE = b"<title>Article</title><h1>Mind2Web 2</h1>" + b"<p>Agentic search systems are evaluated with rubric trees.</p>" * 80
PDF = pdf_bytes("Findings of the paper")


def guarded(content: Route, then: str = "location.reload()") -> Route:
    """A page that shows a check until its button is pressed, which holds for every page of the site."""
    def respond(handler) -> Route:
        if "passed=1" in (handler.headers.get("Cookie") or ""):
            return content
        return Route(403, b"<title>Are you a robot?</title><button onclick=\"document.cookie = 'passed=1; path=/'; "
                          b"%s\">I am a person</button> <a href=/paper>Terms of use</a>" % then.encode())
    return Route(respond=respond)


def for_members(content: Route) -> Route:
    """A page for people who have logged in; the others are led to the login."""
    return Route(respond=lambda handler: content if "member=1" in (handler.headers.get("Cookie") or "")
                 else Route(302, headers={"Location": "/login"}))


ROUTES = {
    "/article": Route(body=ARTICLE),
    "/guarded": guarded(Route(body=ARTICLE)),
    "/guarded-too": guarded(Route(body=ARTICLE)),
    "/guarded-paper": guarded(Route(body=PDF, headers={"Content-Type": "application/pdf"})),
    "/guarded-by-the-start-page": guarded(Route(body=ARTICLE), then="location = '/'"),
    "/": Route(body=b"<title>Home</title>" + b"<p>The latest articles.</p>" * 100),
    "/for-members": for_members(Route(body=ARTICLE)),
    "/login": Route(body=b"<title>Welcome</title><form action=/code><input type=password name=password><button>Log in</button></form>"),
    "/code": Route(body=b"<title>Welcome</title>Enter the 6-digit code from your app.<form action=/member><input name=code>"
                        b"<button>Go on</button></form>"),
    "/member": Route(302, headers={"Location": "/", "Set-Cookie": "member=1; path=/"}),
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
        self.stored[job.owner] = capture

    def changed(self, job):
        states = self.states.setdefault(job.owner, [])
        if states[-1:] != [job.state]:
            states.append(job.state)

    def job(self, path: str, **options) -> Job:
        return Job(self.site.url(path), owner=path, **options)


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


def test_nothing_is_captured_on_the_way_through_a_login(run_in_window, tmp_path):
    async def steps(run):
        await run.window.add([job := run.job("/for-members")])
        await until(lambda: job.state == WAITING)
        assert job.message == "The site asked to log in"
        await job.tab.page.fill("input", "a password")
        await job.tab.page.click("button")
        await until(lambda: "Enter the 6-digit code" in job.message)
        await job.tab.page.click("button")
        await until(lambda: job.elsewhere)  # at the site's start page, as often after a login
        assert (job.state, job.message) == (WAITING, "The tab shows another page than the cited one")
        await asyncio.sleep(1.5)
        assert run.stored == {}  # maybe the site asks for something more, so the person decides when to go on
        await run.window.reopen(job)
        await run.window.finish()

    article = run_in_window(steps).stored["/for-members"]
    assert "Agentic search systems" in article.text and article.final_url.endswith("/for-members")
    preferences = json.loads((tmp_path / "profile" / "chromium" / "Default" / "Preferences").read_text())
    assert preferences["credentials_enable_service"] is preferences["profile"]["password_manager_enabled"] is False


def test_the_page_is_opened_again_if_the_site_shows_another_one_after_its_check(run_in_window):
    async def steps(run):
        await run.window.add([job := run.job("/guarded-by-the-start-page")])
        await until(lambda: job.state == WAITING)
        await job.tab.page.click("button")
        await run.window.finish()

    article = run_in_window(steps).stored["/guarded-by-the-start-page"]
    assert "Agentic search systems" in article.text and article.final_url.endswith("/guarded-by-the-start-page")


def test_a_pdf_that_the_person_opens_on_the_way_is_not_taken_for_the_page(run_in_window):
    async def steps(run):
        await run.window.add([job := run.job("/guarded")])
        await until(lambda: job.state == WAITING)
        await job.tab.page.click("text=Terms of use")
        await until(lambda: job.tab.page.url.endswith("/guarded"))  # opened again, as another page was shown
        await until(lambda: job.state == WAITING)
        assert run.stored == {}
        await job.tab.page.click("button")
        await run.window.finish()

    assert "Agentic search systems" in run_in_window(steps).stored["/guarded"].text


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


def test_pages_are_left_out_while_the_window_opens_but_not_while_they_are_stored(run_in_window):
    async def steps(run):
        opening = asyncio.create_task(run.window.add([early := run.job("/guarded")]))
        await until(lambda: early in run.window.jobs)
        await run.window.skip([early])
        assert early.state == SKIPPED
        await opening

        storing, store = asyncio.Event(), run.store

        async def slow_store(job, capture):
            storing.set()
            await asyncio.sleep(0.5)
            await store(job, capture)

        run.window._store = slow_store
        await run.window.add([late := run.job("/article")])
        await storing.wait()
        await run.window.skip([late])
        assert late.state == STORED

    assert list(run_in_window(steps).stored) == ["/article"]


def test_pages_that_are_added_while_the_window_opens_are_captured(run_in_window):
    async def steps(run):
        await asyncio.gather(*(run.window.add([run.job(path)]) for path in ("/article", "/paper", "/tabs")))
        assert len(run.window.jobs) == 3
        await run.window.finish()

    assert run_in_window(steps).stored.keys() == {"/article", "/paper", "/tabs"}


def test_none_of_many_pages_is_left_out(run_in_window, monkeypatch):
    paths = [f"/page-{number}" for number in range(16)]
    for number, path in enumerate(paths):
        monkeypatch.setitem(ROUTES, path, Route(body=ARTICLE, delay=number % 5 / 20))

    async def steps(run):
        await run.window.add([run.job(path) for path in paths])
        await run.window.finish()

    assert {states[-1] for states in run_in_window(steps).states.values()} == {STORED}


def test_the_window_stays_open_without_its_first_tab(run_in_window):
    async def steps(run):
        first, *others = jobs = [run.job("/guarded"), run.job("/guarded-too"), run.job("/guarded-paper")]
        await run.window.add(jobs)
        await until(lambda: first.state == WAITING)
        [start] = [page for page in first.tab.page.context.pages if page is not first.tab.page]
        await start.close()
        await first.tab.page.click("button")  # after which its tab, the last one, closes
        await run.window.finish()

    assert len(run_in_window(steps).stored) == 3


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
