"""Captures in a browser window, against a local site; the tests do in it what a person would."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import List

import pytest
from patchright.async_api import CDPSession

from judging import pdf_bytes
from local_site import LocalSite, Route
from mind2web2 import capture_window
from mind2web2.capture_window import (ARRIVES, BY_HAND, ELSEWHERE, FAILED, LITTLE_TEXT, LOADING, LOGIN, PDF_GONE,
                                      PDF_INCOMPLETE, QUEUED, SECOND_TAB, SKIPPED, STORED, WAITING, WENT_ON,
                                      CaptureWindow, Job, WindowError)
from mind2web2.utils import page_info_retrieval
from mind2web2.utils.page_info_retrieval import Tab

ARTICLE = b"<title>Article</title><h1>Mind2Web 2</h1>" + b"<p>Agentic search systems are evaluated with rubric trees.</p>" * 80
NEWS = b"<title>News</title><h1>The news of the day</h1>" + b"<p>A quite different page, about another topic.</p>" * 100
PDF = pdf_bytes("Findings of the paper")
AS_PDF = {"Content-Type": "application/pdf"}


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
    "/news": Route(body=NEWS),
    "/guarded": guarded(Route(body=ARTICLE)),
    "/guarded-too": guarded(Route(body=ARTICLE)),
    "/guarded-paper": guarded(Route(body=PDF, headers=AS_PDF)),
    "/guarded-by-the-start-page": guarded(Route(body=ARTICLE), then="location = '/'"),
    "/": Route(body=b"<title>Home</title>" + b"<p>The latest articles.</p>" * 200),
    "/for-members": for_members(Route(body=ARTICLE)),
    "/login": Route(body=b"<title>Welcome</title><form action=/code><input type=password name=password><button>Log in</button></form>"),
    "/code": Route(body=b"<title>Welcome</title>Enter the 6-digit code from your app.<form action=/member><input name=code>"
                        b"<button>Go on</button></form>"),
    "/member": Route(302, headers={"Location": "/", "Set-Cookie": "member=1; path=/"}),
    "/paper": Route(body=PDF, headers=AS_PDF),
    "/tabs": Route(body=b"<title>Tabs</title><p id=text>Overview</p><button onclick=\"text.textContent = 'Details'\">"
                        b"Details</button>"),
    "/landing": Route(body=b"<title>Paper</title><p>Abstract</p><a target=_blank href=/paper>View PDF</a>"),
    "/data": Route(body=b"PK", headers={"Content-Type": "application/zip",
                                        "Content-Disposition": "attachment; filename=data.zip"}),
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
        logging.getLogger("test").info(f"{job.owner}: {job.state} {job.message}")
        states = self.states.setdefault(job.owner, [])
        if states[-1:] != [job.state]:
            states.append(job.state)

    def job(self, path: str, **options) -> Job:
        return Job(self.site.url(path), owner=path, **options)

    def at_sites(self, path: str, count: int, **options) -> List[Job]:
        """Jobs for a page at several sites, whose tabs are thus open at the same time."""
        port = self.site.server.server_port
        return [Job(f"http://site{number}.localhost:{port}{path}", owner=number, **options) for number in range(count)]

    async def waiting(self, path: str, **options) -> Job:
        """A job for the page at ``path``, once it waits for the person."""
        await self.window.add([job := self.job(path, **options)])
        await until(lambda: job.state == WAITING)
        return job


@pytest.fixture
def run_in_window(chromium, tmp_path, monkeypatch):
    """Runs ``steps(run)`` with a window for a local site, and returns the :class:`Run` afterwards."""
    monkeypatch.setenv(capture_window.PROFILE_VARIABLE, str(tmp_path / "profile"))
    for name in ("TEXT_SECONDS", "IMAGE_SECONDS"):  # what the local pages show, they show at once
        monkeypatch.setattr(page_info_retrieval, name, 0.5)
    monkeypatch.setattr(capture_window, "LOOK_EVERY", 0.2)

    def run_steps(steps, **options) -> Run:
        async def main(site):
            run = Run(site, **options)
            try:
                async with asyncio.timeout(30):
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


def page_of(job):
    """The first tab of a job."""
    return job.tabs[0].page


async def waits_for(job, message: str) -> None:
    """Wait until the job says that it waits for this, and goes on to do so."""
    await until(lambda: (job.state, job.message) == (WAITING, message))
    await asyncio.sleep(1)
    assert (job.state, job.message) == (WAITING, message)


CAPTURE, OPEN = "button:text('Capture this tab')", "button:text('Open the cited page')"


# ---------------------------------------------------------------- without a person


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


def test_tabs_that_open_at_once_leave_each_other_their_files(run_in_window):
    async def steps(run):
        await run.window.add(run.at_sites("/paper", 8))
        await run.window.finish()

    run = run_in_window(steps)
    assert {site: run.stored[site].error or run.stored[site].pdf == PDF for site in range(8)} == dict.fromkeys(range(8), True)


def test_the_pages_of_a_site_load_one_after_another(run_in_window, monkeypatch):
    """A site may refuse a browser that asks for several of its pages at once, as bestbuy.com does."""
    loading = set()

    def respond(handler) -> Route:
        alone = not loading
        loading.add(handler.path)
        time.sleep(0.3)
        loading.discard(handler.path)
        return Route(body=ARTICLE) if alone else Route(403, b"<title>Access denied</title>Access denied")

    paths = [f"/product-{number}" for number in range(5)]
    for path in paths:
        monkeypatch.setitem(ROUTES, path, Route(respond=respond))

    async def steps(run):
        await run.window.add([run.job(path) for path in paths])
        await run.window.finish()

    assert {states[-1] for states in run_in_window(steps, patience=1).states.values()} == {STORED}


def test_none_of_many_pages_is_left_out(run_in_window, monkeypatch):
    """More pages than tabs may be open at once, of more sites than may load at once."""
    for number in range(3):
        monkeypatch.setitem(ROUTES, f"/page-{number}", Route(body=ARTICLE, delay=number / 10))

    async def steps(run):
        port = run.site.server.server_port
        await run.window.add([Job(f"http://site{site}.localhost:{port}/page-{number}", owner=(site, number))
                              for site in range(6) for number in range(3)])
        await run.window.finish()

    states = run_in_window(steps).states
    assert len(states) == 18 and {last for *_, last in states.values()} == {STORED}


@pytest.mark.parametrize("path", ["/konto", "/users/sign_in", "/wp-login.php"])
def test_a_login_is_not_taken_for_the_page(run_in_window, monkeypatch, path):
    monkeypatch.setitem(ROUTES, "/report", Route(302, headers={"Location": path}))
    monkeypatch.setitem(ROUTES, path, Route(body=b"<title>Willkommen</title>Kennwort <input type=password>"))

    async def steps(run):
        job = await run.waiting("/report")
        assert job.message == (LOGIN if path == "/konto" else "The site asked to log in")

    assert run_in_window(steps).stored == {}


@pytest.mark.parametrize("body", [b"", "<title>Moment</title>Bitte bestätigen Sie, dass Sie kein Programm sind.".encode()])
def test_a_page_with_hardly_any_text_is_not_captured_unasked(run_in_window, monkeypatch, body):
    monkeypatch.setitem(ROUTES, "/wall", Route(body=body))

    async def steps(run):
        assert (await run.waiting("/wall")).message == LITTLE_TEXT
        await run.window.finish()

    capture = run_in_window(steps, patience=1).stored["/wall"]
    assert (capture.error, capture.blocked) == ("nobody told what to capture", False)


# ---------------------------------------------------------------- what a waiting tab shows is captured by itself


def test_a_check_that_a_person_passes_counts_for_the_other_pages_of_the_site(run_in_window):
    async def steps(run):
        first, second, paper = jobs = [run.job("/guarded"), run.job("/guarded-too"), run.job("/guarded-paper")]
        await run.window.add(jobs)
        await until(lambda: first.state == WAITING)
        assert (first.message, second.state, paper.state) == ("The site refused the browser: HTTP 403", QUEUED, QUEUED)
        await page_of(first).click("text=I am a person")
        await run.window.finish()
        assert not first.confirmed

    run = run_in_window(steps)
    assert run.states == {"/guarded": [QUEUED, LOADING, WAITING, LOADING, STORED],
                          "/guarded-too": [QUEUED, LOADING, STORED], "/guarded-paper": [QUEUED, LOADING, STORED]}
    assert "Agentic search systems" in run.stored["/guarded"].text and run.stored["/guarded-paper"].pdf == PDF


def test_a_pdf_behind_a_check_is_captured(run_in_window):
    async def steps(run):
        paper = await run.waiting("/guarded-paper")
        await page_of(paper).click("text=I am a person")
        await run.window.finish()

    assert run_in_window(steps).stored["/guarded-paper"].pdf == PDF


def test_nothing_is_captured_on_the_way_through_a_login(run_in_window, tmp_path):
    async def steps(run):
        job = await run.waiting("/for-members")
        assert job.message == "The site asked to log in"
        await page_of(job).fill("input", "a password")
        await page_of(job).click("text=Log in")
        await until(lambda: "Enter the 6-digit code" in job.message)
        await page_of(job).click("text=Go on")
        await waits_for(job, ELSEWHERE)  # at the site's start page, as often after a login
        assert page_of(job).url == run.site.url("/") and run.stored == {}
        await page_of(job).click(OPEN)
        await run.window.finish()
        assert not job.confirmed

    article = run_in_window(steps).stored["/for-members"]
    assert "Agentic search systems" in article.text and article.final_url.endswith("/for-members")
    preferences = json.loads((tmp_path / "profile" / "chromium" / "Default" / "Preferences").read_text())
    assert preferences["credentials_enable_service"] is preferences["profile"]["password_manager_enabled"] is False


@pytest.mark.parametrize("step", [
    b"<title>Example</title>Enter what your app shows. <input name=code>",
    b"<title>Example</title><h1>Approve the request</h1> Open the app on your phone, and tap Yes.",
    b"<title>Example</title>Select all images with traffic lights. <button>Verify</button>",
])
def test_a_step_of_a_login_at_the_address_of_the_page_is_not_captured(run_in_window, monkeypatch, step):
    monkeypatch.setitem(ROUTES, "/report", Route(respond=lambda handler: Route(
        body=ARTICLE if "in=1" in (cookie := handler.headers.get("Cookie") or "") else step if "half=1" in cookie
        else b"<title>Log in</title>Log in to continue <button onclick=\"document.cookie = 'half=1'; location.reload()\">OK</button>")))

    async def steps(run):
        job = await run.waiting("/report")
        await page_of(job).click("text=OK")
        await waits_for(job, LITTLE_TEXT)
        assert run.stored == {}
        await page_of(job).evaluate("() => { document.cookie = 'in=1'; location.reload(); }")
        await run.window.finish()

    assert "Agentic search systems" in run_in_window(steps).stored["/report"].text


# ---------------------------------------------------------------- a waiting tab is the person's


def test_a_waiting_tab_is_led_nowhere_unless_the_person_asks(run_in_window):
    async def steps(run):
        job = await run.waiting("/guarded-by-the-start-page")
        await page_of(job).click("text=I am a person")
        await waits_for(job, ELSEWHERE)
        assert page_of(job).url == run.site.url("/") and run.stored == {}
        await page_of(job).click(OPEN)
        await run.window.finish()

    article = run_in_window(steps).stored["/guarded-by-the-start-page"]
    assert "Agentic search systems" in article.text and article.final_url.endswith("/guarded-by-the-start-page")


def test_another_page_is_captured_only_if_the_person_says_so(run_in_window):
    async def steps(run):
        job = await run.waiting("/guarded")
        await page_of(job).goto(run.site.url("/news"))
        await waits_for(job, ELSEWHERE)
        assert run.stored == {}
        await page_of(job).click(CAPTURE)
        await run.window.finish()
        assert job.confirmed

    news = run_in_window(steps).stored["/guarded"]
    assert "A quite different page" in news.text and news.final_url.endswith("/news")


def test_what_a_login_shows_in_its_place_is_not_captured(run_in_window, monkeypatch):
    """The cited page leads to the login, and that to the start page, without a new document or address."""
    login = (b"<title>Account</title><input type=password><button onclick=\"document.title = 'Home'; "
             b"document.body.innerHTML = '<p>The latest articles.</p>'.repeat(200)\">Log in</button>")
    monkeypatch.setitem(ROUTES, "/for-members", Route(302, headers={"Location": "/account"}))
    monkeypatch.setitem(ROUTES, "/account", Route(body=login))

    async def steps(run):
        job = await run.waiting("/for-members")
        await page_of(job).click("text=Log in")
        await waits_for(job, ELSEWHERE)

    assert run_in_window(steps).stored == {}


@pytest.fixture
def article_with_a_next_one(monkeypatch):
    """At /guarded, whose script gives it another address, and leads on without a new document; it loads for a while."""
    script = (b"<script>history.replaceState(null, '', '/guarded/its-title')</script><button onclick=\"history.pushState("
              b"null, '', '/next'); document.querySelector('h1').textContent = 'Next'\">Next</button><img src=/slow.png>")
    monkeypatch.setitem(ROUTES, "/guarded", guarded(Route(body=ARTICLE + script)))
    monkeypatch.setitem(ROUTES, "/slow.png", Route(delay=2, status=404))


def test_a_page_that_changes_its_own_address_is_captured(run_in_window, article_with_a_next_one):
    async def steps(run):
        job = await run.waiting("/guarded")
        await page_of(job).click("text=I am a person")
        await run.window.finish()
        assert not job.confirmed

    article = run_in_window(steps).stored["/guarded"]
    assert "Mind2Web 2" in article.text and article.final_url.endswith("/guarded/its-title")


def test_what_the_person_goes_on_to_in_the_same_document_is_not_captured(run_in_window, article_with_a_next_one):
    async def steps(run):
        job = await run.waiting("/guarded")
        await page_of(job).click("text=I am a person")
        await until(lambda: job.message == ARRIVES)
        await page_of(job).click("text=Next")
        await waits_for(job, ELSEWHERE)

    assert run_in_window(steps).stored == {}


def test_what_is_opened_while_the_page_loads_is_not_taken_for_it(run_in_window, monkeypatch):
    load = Tab.load

    async def load_and_follow_a_link(tab, *args, **options):
        failure = await load(tab, *args, **options)
        await tab.page.click("a")
        await tab.page.wait_for_url("**/news")
        return failure

    monkeypatch.setitem(ROUTES, "/linked", Route(body=ARTICLE + b"<a href=/news>All the news</a>"))
    monkeypatch.setattr(Tab, "load", load_and_follow_a_link)

    async def steps(run):
        await waits_for(await run.waiting("/linked"), ELSEWHERE)

    assert run_in_window(steps).stored == {}


@pytest.fixture
def loading(monkeypatch):
    """Adds a job for the page /check, which shows ``body`` at once but loads for a while, and returns it."""
    monkeypatch.setitem(ROUTES, "/slow.png", Route(delay=2, status=404))

    async def add_job(run, body: bytes):
        monkeypatch.setitem(ROUTES, "/check", Route(403, b"<title>Are you a robot?</title><img src=/slow.png>" + body))
        await run.window.add([job := run.job("/check")])
        await until(lambda: job.tabs and page_of(job).url == run.site.url("/check"))
        return job
    return add_job


@pytest.mark.parametrize("in_frame, connected_after, leads_on_after", [
    (False, 0, 0), (True, 0, 0), (False, 1, 0), (False, 1, 1.3)])
def test_a_person_may_be_quicker_than_the_page_loads(run_in_window, monkeypatch, loading,
                                                     in_frame, connected_after, leads_on_after):
    """They pass a check, which then leads to the start page.  The page is not told of clicks in a CAPTCHA's frame.

    The program may still be about to connect to the page when they click, so that this cannot be told to it yet.
    """
    monkeypatch.setitem(ROUTES, "/captcha", Route(body=b"<button onclick=\"parent.postMessage(1, '*')\">I am a person</button>"))
    send = CDPSession.send

    async def send_and_connect_slowly(session, method, params=None):
        if method == "Page.createIsolatedWorld":
            await asyncio.sleep(connected_after)
        return await send(session, method, params)

    monkeypatch.setattr(CDPSession, "send", send_and_connect_slowly)
    lead_on = f"setTimeout(() => location = '/', {leads_on_after * 1000})"

    async def steps(run):
        frame = f"<iframe src='http://captcha.localhost:{run.site.server.server_port}/captcha'></iframe>"
        job = await loading(run, (f"<script>onmessage = () => {lead_on}</script>{frame}" if in_frame else
                                  f"<button onclick=\"{lead_on}\">I am a person</button>").encode())
        await asyncio.sleep(0.2)  # nobody is quicker than that
        await (page_of(job).frame_locator("iframe") if in_frame else page_of(job)).locator("button").click()
        assert job.state == LOADING
        await waits_for(job, ELSEWHERE)

    assert run_in_window(steps).stored == {}


def test_a_page_to_which_the_site_itself_leads_is_captured(run_in_window, monkeypatch):
    monkeypatch.setitem(ROUTES, "/doi", Route(302, headers={"Location": "/resolver"}))
    monkeypatch.setitem(ROUTES, "/resolver", Route(body=b"<script>setTimeout(() => location = '/article', 400)</script>"))

    async def steps(run):
        await run.window.add([job := run.job("/doi")])
        await run.window.finish()
        assert not job.confirmed

    assert run_in_window(steps).stored["/doi"].final_url.endswith("/article")


def test_a_file_that_the_person_opens_in_a_second_tab_is_not_taken_for_the_page(run_in_window, monkeypatch, loading):
    monkeypatch.setitem(ROUTES, "/help", Route(body=b"<title>Help</title><a href=/paper>Terms of use</a>"))

    async def steps(run):
        job = await loading(run, b"<a target=_blank href=/help>Help</a>")
        await page_of(job).click("text=Help")
        await until(lambda: len(job.tabs) == 2 and job.state == WAITING)
        await job.tabs[1].page.click("text=Terms of use")
        await asyncio.sleep(1)
        assert job.state == WAITING

    assert run_in_window(steps).stored == {}


# ---------------------------------------------------------------- the person captures a tab


def test_a_person_decides_when_a_page_is_captured(run_in_window):
    async def steps(run):
        by_hand = await run.waiting("/tabs", by_hand=True)
        await page_of(by_hand).click("text=Details")
        await waits_for(by_hand, BY_HAND)  # although nothing seems wrong with the page
        await page_of(by_hand).click(CAPTURE)
        await run.window.finish()
        as_it_is = await run.waiting("/guarded")
        await page_of(as_it_is).click(CAPTURE)
        await run.window.finish()
        assert by_hand.confirmed and as_it_is.confirmed

    run = run_in_window(steps)
    assert run.stored["/tabs"].text.split() == ["Details", "Details"]  # and nothing of the panel
    assert run.stored["/guarded"].ok and "I am a person" in run.stored["/guarded"].text


def test_a_tab_is_captured_as_it_is_at_the_click(run_in_window, monkeypatch):
    """The page has not loaded completely by then, and never would."""
    monkeypatch.setitem(ROUTES, "/moved", Route(body=NEWS + b"<img src=/slow.png>"))
    monkeypatch.setitem(ROUTES, "/slow.png", Route(delay=8, status=404))

    async def steps(run):
        job = await run.waiting("/guarded")
        await page_of(job).goto(run.site.url("/moved"), wait_until="commit")
        await until(lambda: job.message == ELSEWHERE)
        start = time.monotonic()
        await page_of(job).click(CAPTURE)
        await run.window.finish()
        assert time.monotonic() - start < 5

    assert "A quite different page" in run_in_window(steps).stored["/guarded"].text


@pytest.mark.parametrize("path, button, in_place", [("/tabs", CAPTURE, False), ("/tabs", CAPTURE, True),
                                                    ("/guarded", "text=I am a person", True)])
def test_nothing_is_stored_if_the_tab_goes_on_while_it_is_captured(run_in_window, monkeypatch, path, button, in_place):
    read, interruptions = Tab.read, iter([NEWS.decode()])

    async def read_while_the_site_goes_on(tab, **options):
        for news in interruptions:
            if in_place:
                await tab.page.evaluate("(news) => { document.body.innerHTML = news; }", news)
            else:
                await tab.page.goto(tab.page.url.rsplit("/", 1)[0] + "/news")
        return await read(tab, **options)

    async def steps(run):
        job = await run.waiting(path, by_hand=button == CAPTURE)
        monkeypatch.setattr(Tab, "read", read_while_the_site_goes_on)
        await page_of(job).click(button)
        await waits_for(job, WENT_ON)
        assert run.stored == {} and not job.confirmed
        await page_of(job).click(CAPTURE)
        await run.window.finish()

    assert "A quite different page" in run_in_window(steps).stored[path].text


def test_a_click_that_comes_too_late_captures_nothing_else(run_in_window):
    async def steps(run):
        job = await run.waiting("/tabs", by_hand=True)
        window, tab = run.window, job.tabs[0]
        await tab.page.click(CAPTURE)
        await tab.page.goto(run.site.url("/news"))
        assert await window._read(job, tab, lambda view: WENT_ON) == WENT_ON

    assert run_in_window(steps).stored == {}


def test_clicks_have_no_effect_while_the_tab_is_captured(run_in_window, monkeypatch):
    read = Tab.read

    async def read_while_the_person_clicks(tab, **options):
        box = await tab.page.locator("button").first.bounding_box()
        await tab.page.mouse.click(box["x"] + 5, box["y"] + 5)
        return await read(tab, **options)

    async def steps(run):
        job = await run.waiting("/tabs", by_hand=True)
        monkeypatch.setattr(Tab, "read", read_while_the_person_clicks)
        await page_of(job).click(CAPTURE)
        await run.window.finish()

    assert "Overview" in run_in_window(steps).stored["/tabs"].text


def test_a_pdf_that_the_site_sends_only_once_can_be_captured(run_in_window, monkeypatch):
    sent = []
    monkeypatch.setitem(ROUTES, "/once", Route(respond=lambda handler: sent.append(1) or (
        Route(body=PDF, headers=AS_PDF) if len(sent) == 1 else Route(body=b"This link has expired"))))

    async def steps(run):
        job = await run.waiting("/guarded")
        await page_of(job).goto(run.site.url("/once"))
        await waits_for(job, ELSEWHERE)
        assert run.stored == {}
        await page_of(job).click(CAPTURE)
        await run.window.finish()

    assert run_in_window(steps).stored["/guarded"].pdf == PDF and len(sent) == 1


def test_scripts_of_the_page_cannot_use_the_panel(run_in_window, monkeypatch):
    monkeypatch.setitem(ROUTES, "/curious", Route(body=b"<title>Tabs</title><p>Overview</p><script>setInterval(() => {"
                                                       b"for (const element of document.documentElement.children) element.click();"
                                                       b"document.title = [typeof panel, document.documentElement.lastChild.shadowRoot]"
                                                       b"}, 50)</script>"))

    async def steps(run):
        job = await run.waiting("/curious", by_hand=True)
        await page_of(job).wait_for_selector(CAPTURE)
        await waits_for(job, BY_HAND)
        assert await page_of(job).title() == "undefined,"

    assert run_in_window(steps).stored == {}


def test_the_panel_can_be_moved_and_used_above_a_dialog(run_in_window, monkeypatch):
    monkeypatch.setitem(ROUTES, "/dialog", Route(body=b"<title>Dialog</title><dialog>Welcome</dialog><script>"
                                                      b"document.querySelector('dialog').showModal()</script>"))

    async def steps(run):
        job = await run.waiting("/dialog", by_hand=True)
        page = page_of(job)
        before = await page.locator("h1").bounding_box()
        await page.mouse.move(before["x"] + 5, before["y"] + 5)
        await page.mouse.down()
        await page.mouse.move(before["x"] + 105, before["y"] - 45, steps=3)
        await page.mouse.up()
        after = await page.locator("h1").bounding_box()
        assert (round(after["x"] - before["x"]), round(after["y"] - before["y"])) == (100, -50)
        await page.click(CAPTURE)
        await run.window.finish()

    assert run_in_window(steps).stored["/dialog"].ok


# ---------------------------------------------------------------- several tabs


def test_a_second_tab_is_captured_if_the_person_says_so(run_in_window):
    async def steps(run):
        job = await run.waiting("/landing", by_hand=True)
        await page_of(job).click("text=View PDF")
        await until(lambda: len(job.tabs) == 2)
        second = job.tabs[1].page
        await second.wait_for_selector(f"text={SECOND_TAB}")
        await second.click(CAPTURE)
        await run.window.finish()

    assert run_in_window(steps).stored["/landing"].pdf == PDF


def test_a_pdf_that_the_site_does_not_send_again_is_not_captured(run_in_window, monkeypatch):
    sent = []
    monkeypatch.setitem(ROUTES, "/paper", Route(respond=lambda handler: sent.append(1) or (
        Route(body=PDF, headers=AS_PDF) if len(sent) == 1 else Route(body=b"This link has expired"))))

    async def steps(run):
        job = await run.waiting("/landing", by_hand=True)
        await page_of(job).click("text=View PDF")
        await until(lambda: len(job.tabs) == 2)
        await job.tabs[1].page.click(CAPTURE)
        await job.tabs[1].page.wait_for_selector(f"text={PDF_GONE}")

    assert run_in_window(steps).stored == {}


def test_a_pdf_that_breaks_off_is_not_captured(run_in_window, monkeypatch):
    responses = iter([Route(body=PDF, headers=AS_PDF, breaks_off=True), Route(body=PDF, headers=AS_PDF)])
    monkeypatch.setitem(ROUTES, "/guarded-paper", guarded(Route(respond=lambda handler: next(responses))))

    async def steps(run):
        job = await run.waiting("/guarded-paper")
        await page_of(job).click("text=I am a person")
        await waits_for(job, PDF_INCOMPLETE)
        assert run.stored == {}
        await page_of(job).click("text=I am a person")
        await run.window.finish()

    assert run_in_window(steps).stored["/guarded-paper"].pdf == PDF


def test_the_person_goes_on_in_a_second_tab(run_in_window, monkeypatch):
    """They close the first one before the site has answered in the other."""
    monkeypatch.setitem(ROUTES, "/paper", Route(body=PDF, headers=AS_PDF, delay=1))

    async def steps(run):
        job = await run.waiting("/landing", by_hand=True)
        await page_of(job).click("text=View PDF")
        await page_of(job).close()
        await until(lambda: job.tabs)
        await page_of(job).click(CAPTURE)
        await run.window.finish()

    assert run_in_window(steps).stored["/landing"].pdf == PDF


def test_the_person_answers_what_a_site_asks_in_a_dialog(run_in_window, monkeypatch):
    monkeypatch.setitem(ROUTES, "/for-adults", Route(403, b"<title>Check</title><button onclick=\"if (confirm("
                                                          b"'Are you 18 or older?')) location = '/news'\">Enter</button>"))

    async def steps(run):
        job = await run.waiting("/for-adults")
        hand = await page_of(job).context.new_cdp_session(page_of(job))
        await hand.send("Page.enable")
        dialog = asyncio.get_running_loop().create_future()
        hand.on("Page.javascriptDialogOpening", lambda event: dialog.set_result(event["message"]))
        entering = asyncio.ensure_future(page_of(job).click("text=Enter"))
        assert await dialog == "Are you 18 or older?"
        await asyncio.sleep(1)
        await hand.send("Page.handleJavaScriptDialog", {"accept": True})
        await entering
        await waits_for(job, ELSEWHERE)

    run_in_window(steps)


@pytest.mark.parametrize("goes_on", [False, True])
def test_the_next_tab_comes_to_the_front_unless_the_person_is_in_another_one(run_in_window, monkeypatch, goes_on):
    show, shown = CaptureWindow.show, []
    read, gone_on = Tab.read, asyncio.Event()

    async def show_and_note(window, job):
        shown.append(job)
        await show(window, job)

    async def read_once_the_person_has_gone_on(tab, **options):
        await gone_on.wait()
        return await read(tab, **options)

    monkeypatch.setattr(CaptureWindow, "show", show_and_note)
    monkeypatch.setattr(Tab, "read", read_once_the_person_has_gone_on)

    async def steps(run):
        first, second, third = jobs = run.at_sites("/tabs", 3, by_hand=True)
        await run.window.add(jobs)
        await until(lambda: all(job.state == WAITING for job in jobs))
        assert len(shown) == 1
        await page_of(first).click(CAPTURE)
        if goes_on:
            await page_of(third).click("text=Details")
        gone_on.set()
        await until(lambda: first.over)
        await asyncio.sleep(0.5)
        assert shown[1:] == ([] if goes_on else [second])

    run_in_window(steps)


def test_the_person_keeps_what_they_download(run_in_window, tmp_path):
    preferences = tmp_path / "profile" / "chromium" / "Default" / "Preferences"
    preferences.parent.mkdir(parents=True)
    preferences.write_text(json.dumps({"download": {"default_directory": str(tmp_path / "downloads")}}))

    async def steps(run):
        job = await run.waiting("/guarded")
        await page_of(job).evaluate("""() => {
            document.body.innerHTML = '<a href=/data download>Data</a>';
            document.querySelector('a').click();
        }""")
        await until((tmp_path / "downloads" / "data.zip").exists)

    run_in_window(steps)
    assert (tmp_path / "downloads" / "data.zip").read_bytes() == b"PK"


def test_a_page_is_left_out_once_all_of_its_tabs_are_closed(run_in_window):
    async def steps(run):
        job = await run.waiting("/landing", by_hand=True)
        await page_of(job).click("text=View PDF")
        await until(lambda: len(job.tabs) == 2)
        await page_of(job).close()
        await waits_for(job, BY_HAND)
        await page_of(job).close()
        await run.window.finish()
        assert job.state == SKIPPED

    assert run_in_window(steps).stored == {}


# ---------------------------------------------------------------- leaving pages out


def test_a_person_can_leave_pages_out(run_in_window):
    async def steps(run):
        closed, skipped, queued = jobs = [run.job("/guarded"), run.job("/guarded-too"), run.job("/guarded-paper")]
        await run.window.add(jobs)
        await until(lambda: closed.state == WAITING)
        await page_of(closed).close()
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


def test_a_page_that_nobody_helps_with_fails_after_a_while(run_in_window):
    async def steps(run):
        await run.window.add([job := run.job("/guarded")])
        await run.window.finish()
        assert job.in_vain

    capture = run_in_window(steps, patience=1).stored["/guarded"]
    assert (capture.error, capture.blocked) == ("blocked: HTTP 403", True)


@pytest.mark.parametrize("in_second_tab", [False, True])
def test_a_page_waits_longer_while_the_person_is_busy(run_in_window, monkeypatch, in_second_tab):
    monkeypatch.setitem(ROUTES, "/form", Route(403, b"<title>Form</title><input><a target=_blank href=/form>Log in</a>"))

    async def steps(run):
        busy = await run.waiting("/form")
        if in_second_tab:
            await page_of(busy).click("text=Log in")
            await until(lambda: len(busy.tabs) == 2)
        start = time.monotonic()
        while time.monotonic() - start < 4:
            await busy.tabs[-1].page.type("input", "x")
            await asyncio.sleep(0.5)
        assert busy.state == WAITING
        await run.window.finish()

    assert run_in_window(steps, patience=2).stored["/form"].blocked


def test_a_pdf_may_take_longer_to_arrive_than_the_person_is_waited_for(run_in_window, monkeypatch):
    monkeypatch.setitem(ROUTES, "/guarded-paper", guarded(Route(body=PDF, headers=AS_PDF, pause=3)))

    async def steps(run):
        job = await run.waiting("/guarded-paper")
        await page_of(job).click("text=I am a person")
        await run.window.finish()

    assert run_in_window(steps, patience=1.5).stored["/guarded-paper"].pdf == PDF


def test_a_tab_that_crashes_is_not_waited_for(run_in_window):
    async def steps(run):
        job = await run.waiting("/guarded")
        browser = await page_of(job).context.new_cdp_session(page_of(job))
        await asyncio.gather(browser.send("Page.crash"), run.window.finish(), return_exceptions=True)

    assert run_in_window(steps).stored["/guarded"].error == "the tab crashed"


@pytest.mark.parametrize("path, button", [("/guarded", "text=I am a person"), ("/article", CAPTURE)])
def test_a_capture_may_take_longer_than_the_person_is_waited_for(run_in_window, monkeypatch, path, button):
    read = Tab.read

    async def read_slowly(tab, **options):
        await asyncio.sleep(3)
        return await read(tab, **options)

    async def steps(run):
        job = await run.waiting(path, by_hand=button == CAPTURE)
        monkeypatch.setattr(Tab, "read", read_slowly)
        await page_of(job).click(button)
        await run.window.finish()

    capture = run_in_window(steps, patience=2).stored[path]
    assert capture.ok and "Agentic search systems" in capture.text


# ---------------------------------------------------------------- the window


def test_pages_that_are_added_while_the_window_opens_are_captured(run_in_window):
    async def steps(run):
        await asyncio.gather(*(run.window.add([run.job(path)]) for path in ("/article", "/paper", "/news")))
        assert len(run.window.jobs) == 3
        await run.window.finish()

    assert run_in_window(steps).stored.keys() == {"/article", "/paper", "/news"}


def test_the_window_stays_open_without_its_first_tab(run_in_window):
    async def steps(run):
        first, *others = jobs = [run.job("/guarded"), run.job("/guarded-too"), run.job("/guarded-paper")]
        await run.window.add(jobs)
        await until(lambda: first.state == WAITING)
        [start] = [page for page in page_of(first).context.pages if page is not page_of(first)]
        await start.close()
        await page_of(first).click("text=I am a person")  # after which its tab, the last one, closes
        await run.window.finish()

    assert len(run_in_window(steps).stored) == 3


def test_closing_the_window_leaves_out_what_is_not_over(run_in_window):
    async def steps(run):
        await run.window.add([first := run.job("/guarded"), run.job("/guarded-too")])
        await until(lambda: first.state == WAITING)
        for page in list(page_of(first).context.pages):
            await page.close()
        await run.window.finish()

    run = run_in_window(steps)
    assert [states[-1] for states in run.states.values()] == [SKIPPED, SKIPPED] and run.stored == {}


@pytest.mark.parametrize("whole_window", [False, True])
def test_pages_that_are_closed_while_they_load_are_left_out(run_in_window, monkeypatch, whole_window):
    monkeypatch.setitem(ROUTES, "/slow", Route(body=ARTICLE, delay=5))

    async def steps(run):
        jobs = run.at_sites("/slow", 5 if whole_window else 1)
        await run.window.add(jobs)
        await until(lambda: len(run.site.requests) == min(len(jobs), 4))
        start = time.monotonic()
        for page in list(page_of(jobs[0]).context.pages) if whole_window else [page_of(jobs[0])]:
            await page.close()
        await run.window.finish()
        assert time.monotonic() - start < 3

    run = run_in_window(steps)
    assert {states[-1] for states in run.states.values()} == {SKIPPED} and run.stored == {}


def test_a_window_that_cannot_be_opened_is_an_error(run_in_window):
    async def steps(run):
        await run.window.add([run.job("/tabs", by_hand=True)])
        other = Run(run.site)
        with pytest.raises(WindowError, match="already open"):
            await other.window.add([other.job("/article")])
        assert other.window.jobs == []

    run_in_window(steps)
