"""Browser capture against a local server: what is captured, what is a failure, and what is a refusal."""
from __future__ import annotations

import asyncio
import gzip
import io
import logging
import re
import time

import pytest
from patchright.async_api import async_playwright
from PIL import Image

from judging import pdf_bytes, png
from local_site import HTML, LocalSite, Route, unused_port_url
from mind2web2.utils import page_info_retrieval
from mind2web2.utils.page_info_retrieval import BatchBrowserManager, Capture, Tab, detect_block

LOGGER = logging.getLogger("test")

NAVIGATION_TIMEOUT = 8
"""Seconds; generous, so that a loaded machine still loads the local pages in time."""
WAITS = {"TEXT_SECONDS": 1, "IMAGE_SECONDS": 1, "CHALLENGE_SECONDS": 10, "PART_SECONDS": 1, "FETCH_SECONDS": 4}
"""How long the captures wait for what the local pages show at once or never."""
CHALLENGE_SECONDS = 4
"""When the local bot check passes: later than a page with little text is captured, so that the capture shows
the content only if it waits for the check."""

ARTICLE = ("<html><head><title>Article</title></head><body><h1>Mind2Web 2</h1>"
           + "<p>Agentic search systems are evaluated with rubric trees.</p>" * 80
           + "<p>Some sites ask you to verify you are a human.</p></body></html>").encode()


def challenge(title: str) -> Route:
    """A bot check that passes by itself: a 403 page that, after :data:`CHALLENGE_SECONDS`, sets a
    cookie and reloads into the content."""
    def respond(handler) -> Route:
        if "passed=1" in (handler.headers.get("Cookie") or ""):
            return Route(body=ARTICLE)
        return Route(403, f"<title>{title}</title><script>setTimeout(() => {{ document.cookie = 'passed=1; path=/'; "
                          f"location.reload(); }}, {CHALLENGE_SECONDS * 1000})</script>One moment".encode())
    return Route(respond=respond)


def for_browsers_with(name: str, value: str) -> Route:
    """The article for a browser that sends this header, and a refusal for the others."""
    return Route(respond=lambda handler: Route(body=ARTICLE) if handler.headers.get(name) == value else Route(403))


PDF = pdf_bytes("Findings of the paper")
PDF_TYPE = {"Content-Type": "application/pdf"}
ROWS = "".join(f"<div style='height:100px;background:rgb({i % 16 * 16},{i // 16 * 16},128)'>row {i}</div>"
               for i in range(200))


def html(body: str, title: str = "Page") -> Route:
    return Route(body=f"<!doctype html><title>{title}</title><body style='margin:0'>{body}</body>".encode())


NOWHERE = unused_port_url()

OUTCOMES = {
    "/article": Route(body=ARTICLE),
    "/leads-on-to-nowhere": html(f"One moment<script>setTimeout(() => location.replace('{NOWHERE}'), 300)</script>"),
    "/refreshes-to-nowhere": html(f"<meta http-equiv='refresh' content='0;url={NOWHERE}'>One moment"),
    "/moved": Route(302, headers={"Location": "/article"}),
    "/forbidden": Route(403, b"<html><head><title>403 Forbidden</title></head><body>Forbidden</body></html>"),
    "/forbidden-without-a-page": Route(403),
    "/article-sent-with-403": Route(403, ARTICLE),
    "/challenge": challenge("Just a moment..."),
    "/verified": challenge("Verifying your browser | Site"),
    "/robot-check": Route(body=b"<html><head><title>Robot or human?</title></head>"
                               b"<body>Activate and hold the button to confirm that you are human.</body></html>"),
    "/refuses-ordinary-browsers": for_browsers_with("Accept-Language", "en-US"),
    "/rate-limited": Route(429, b"<html><head><title>429 Too Many Requests</title></head>"
                                b"<body>Too many requests</body></html>"),
    "/unavailable": Route(503, b"<html><head><title>503</title></head><body>Service Unavailable</body></html>"),
    "/article-sent-with-503": Route(503, ARTICLE),
    "/missing": Route(404, b"<html><head><title>Not found</title></head><body>No such page</body></html>"),
    "/missing-without-a-page": Route(404),
    "/blank": html("<script>document.title = ''</script>"),
    "/picture": Route(body=png(), headers={"Content-Type": "image/png"}),
    "/download": Route(body=b"PK\x03\x04 zip bytes",
                       headers={"Content-Type": "application/zip",
                                "Content-Disposition": "attachment; filename=data.zip"}),
    "/zip": Route(body=b"PK\x03\x04 zip bytes", headers={"Content-Type": "application/zip"}),
    "/starts-a-download": html("<h1>Thank you for downloading</h1>"
                               "<script>setTimeout(() => { location.href = '/download' }, 300)</script>"),
    "/hang": Route(body=b"too late", delay=3 * NAVIGATION_TIMEOUT),
    "/broken-off-paper": Route(body=PDF, headers=PDF_TYPE, breaks_off=True),
    "/broken-off-compressed-paper": Route(body=gzip.compress(PDF), headers=PDF_TYPE | {"Content-Encoding": "gzip"},
                                          breaks_off=True),
    "/stalled-paper": Route(body=PDF, headers=PDF_TYPE, pause=5 * WAITS["PART_SECONDS"]),
}
PAPERS = {  # which a browser shows in a viewer or downloads
    "/paper": Route(body=PDF, headers=PDF_TYPE),
    "/paper-link": Route(302, headers={"Location": "/paper"}),
    "/paper-download": Route(body=PDF, headers=PDF_TYPE | {"Content-Disposition": "attachment; filename=a.pdf"}),
    "/paper-as-bytes": Route(body=PDF, headers={"Content-Type": "application/octet-stream"}),
    "/paper-compressed": Route(body=gzip.compress(PDF), headers=PDF_TYPE | {"Content-Encoding": "gzip"}),
    "/paper-guarded": Route(body=PDF, headers=PDF_TYPE | {"Content-Security-Policy": "default-src 'none'; sandbox",
                                                          "Cache-Control": "no-store"}),
    "/paper-by-script": html("<script>location.href = '/paper'</script>"),
    "/paper-after-a-while": html("Your download will start"
                                 "<script>setTimeout(() => { location.href = '/paper' }, 700)</script>"),
}
LAYOUTS = {  # of which a picture of the window and the plain HTML would not show everything
    "/tall": html("<div style='height:100vh;background:red'>as high as the window</div>" + ROWS),
    "/app": html("<style>html, body { height: 100%; overflow: hidden }</style><div style='height:100vh;"
                 "overflow-y:auto'>" + ROWS[:ROWS.index("row 30<") + 12] + "</div>"),
    "/without-scripts": Route(body=ARTICLE, headers=HTML | {"Content-Security-Policy": "sandbox"}),
    "/components": html("<div id='outer'></div><script>const root = outer.attachShadow({mode: 'open'});"
                        "root.innerHTML = '<p>Text in a shadow root</p><div></div>';"
                        "root.querySelector('div').attachShadow({mode: 'open'}).innerHTML = '<p>and in one inside</p>'"
                        "</script>"),
    "/paper-in-a-frame": html("<h1>About the paper</h1><iframe src='/paper'></iframe>"),
}
FRAME = "<nav>" + "<a href='/article'>Your library</a> " * 40 + "</nav><main id='main'></main>"
"""What a web app shows at once: enough text for a page, but not what the page is about."""
APPS = {  # which get what they show by requests of their own
    "/app-that-fetches": html(FRAME + "<script>fetch('/data').then((r) => r.text())"
                                      ".then((text) => { main.textContent = text })</script>"),
    "/app-that-fetches-twice": html(FRAME + "<script>fetch('/data').then(() => fetch('/data')).then((r) => r.text())"
                                            ".then((text) => { main.textContent = text })</script>"),
    "/app-that-keeps-a-request-open": html(FRAME + "<main>Shown at once</main><script>fetch('/hang')</script>"),
    "/data": Route(body=b"19.7M monthly listeners", headers={"Content-Type": "text/plain"}, delay=1.2),
}
ROUTES = OUTCOMES | PAPERS | LAYOUTS | APPS


def outcome(capture) -> dict:
    return {"ok": capture.ok, "blocked": capture.blocked, "status": capture.status,
            "error": capture.error.split(":")[0] if capture.error else None}


async def capture_all(urls: dict[str, str], attempts: int = 1) -> dict:
    async with BatchBrowserManager(max_retries=attempts, max_concurrent_pages=6,
                                   page_timeout=60, navigation_timeout=NAVIGATION_TIMEOUT) as browser:
        results = await asyncio.gather(*(browser.capture(url, LOGGER) for url in urls.values()))
    return dict(zip(urls, results))


@pytest.fixture(scope="module")
def site_and_captures(chromium):
    with LocalSite(ROUTES) as site, pytest.MonkeyPatch.context() as patch:
        for name, seconds in WAITS.items():
            patch.setattr(page_info_retrieval, name, seconds)
        urls = {path: site.url(path) for path in ROUTES} | {"refused": unused_port_url()}
        return site, asyncio.run(capture_all(urls))


@pytest.fixture(scope="module")
def captures(site_and_captures):
    return site_and_captures[1]


def test_capture_outcomes(captures):
    incomplete = {"ok": False, "blocked": False, "status": 200, "error": "the file did not arrive completely"}
    assert {name: outcome(captures[name]) for name in [*OUTCOMES, "refused"]} == {
        "/article": {"ok": True, "blocked": False, "status": 200, "error": None},
        # not the browser's own error page, which it shows in their place
        "/leads-on-to-nowhere": {"ok": False, "blocked": False, "status": None, "error": "navigation failed"},
        "/refreshes-to-nowhere": {"ok": False, "blocked": False, "status": None, "error": "navigation failed"},
        "/moved": {"ok": True, "blocked": False, "status": 200, "error": None},  # the redirect's target
        "/forbidden": {"ok": False, "blocked": True, "status": 403, "error": "blocked"},
        "/forbidden-without-a-page": {"ok": False, "blocked": True, "status": 403, "error": "blocked"},
        "/article-sent-with-403": {"ok": True, "blocked": False, "status": 403, "error": None},
        "/challenge": {"ok": True, "blocked": False, "status": 200, "error": None},  # passed while waited for
        "/verified": {"ok": True, "blocked": False, "status": 200, "error": None},
        "/robot-check": {"ok": False, "blocked": True, "status": 200, "error": "blocked"},
        "/refuses-ordinary-browsers": {"ok": True, "blocked": False, "status": 200, "error": None},
        "/rate-limited": {"ok": False, "blocked": False, "status": 429, "error": "HTTP 429"},
        "/unavailable": {"ok": False, "blocked": False, "status": 503, "error": "HTTP 503"},
        "/article-sent-with-503": {"ok": True, "blocked": False, "status": 503, "error": None},
        "/missing": {"ok": True, "blocked": False, "status": 404, "error": None},  # captured as it renders
        "/missing-without-a-page": {"ok": False, "blocked": False, "status": 404, "error": "HTTP 404"},
        "/blank": {"ok": False, "blocked": False, "status": 200, "error": "the page is blank"},
        "/picture": {"ok": True, "blocked": False, "status": 200, "error": None},  # has no text either
        "/download": {"ok": False, "blocked": False, "status": 200, "error": "the URL serves a file that is not a PDF"},
        "/zip": {"ok": False, "blocked": False, "status": None, "error": "the site sends it as a file to download"},
        "/starts-a-download": {"ok": True, "blocked": False, "status": 200, "error": None},
        "/hang": {"ok": False, "blocked": False, "status": None, "error": "navigation failed"},
        "/broken-off-paper": incomplete,
        "/broken-off-compressed-paper": incomplete,
        "/stalled-paper": incomplete,
        "refused": {"ok": False, "blocked": False, "status": None, "error": "navigation failed"},
    }


def test_a_failure_names_the_error_of_the_network(captures):
    assert captures["refused"].error == "navigation failed: net::ERR_CONNECTION_REFUSED"
    assert captures["/leads-on-to-nowhere"].error == "navigation failed: net::ERR_CONNECTION_REFUSED"


def test_a_connection_that_the_site_breaks_off_is_a_refusal():
    """So that the page is tried in the other kinds of browser, and a person is told that a window may help."""
    refused = page_info_retrieval._not_loaded("net::ERR_HTTP2_PROTOCOL_ERROR")
    assert refused.blocked and refused.error == "blocked: it broke off the connection (net::ERR_HTTP2_PROTOCOL_ERROR)"
    assert not page_info_retrieval._not_loaded("net::ERR_NAME_NOT_RESOLVED").blocked


def test_a_page_is_captured_with_what_it_fetches(captures):
    """A web app shows its frame at once, and what it is about only when its requests have been answered."""
    assert "19.7M monthly listeners" in captures["/app-that-fetches"].text
    assert "19.7M monthly listeners" in captures["/app-that-fetches-twice"].text


def test_a_request_that_stays_open_does_not_keep_a_page_from_being_captured(captures):
    assert "Shown at once" in captures["/app-that-keeps-a-request-open"].text


def test_a_captured_page_has_its_text_and_a_screenshot(captures):
    article = captures["/article"]
    assert "Agentic search systems are evaluated with rubric trees." in article.text
    [picture] = pictures(article)
    assert picture.width == 1100 and picture.height > 750  # the whole page, which is taller than the window
    assert "Agentic search systems" in captures["/challenge"].text
    assert captures["/without-scripts"].text == article.text  # a page in which not even timers run


def pictures(capture: Capture) -> list[Image.Image]:
    return [Image.open(io.BytesIO(part)).convert("RGB") for part in capture.screenshot]


def test_a_url_that_serves_a_pdf_gives_the_file_whichever_way_it_is_served(captures):
    assert {name: (captures[name].error, captures[name].pdf == PDF) for name in PAPERS} == {
        name: (None, True) for name in PAPERS}
    direct = captures["/paper"].final_url
    assert direct.endswith("/paper")
    assert {captures[name].final_url for name in ("/paper-link", "/paper-by-script", "/paper-after-a-while")} == {direct}
    in_a_frame = captures["/paper-in-a-frame"]
    assert (in_a_frame.pdf, in_a_frame.text) == (None, "# About the paper\n")


def test_a_pdf_that_breaks_off_is_requested_again(chromium):
    responses = iter([Route(body=PDF, headers=PDF_TYPE, breaks_off=True), Route(body=PDF, headers=PDF_TYPE)])
    with LocalSite({"/paper": Route(respond=lambda handler: next(responses))}) as site:
        [capture] = asyncio.run(capture_all({"/paper": site.url("/paper")}, attempts=2)).values()
    assert capture.pdf == PDF


def test_a_pdf_that_is_too_large_is_a_failure(monkeypatch, chromium):
    monkeypatch.setattr(page_info_retrieval, "MAX_PDF_BYTES", 1000)
    large = Route(body=PDF + bytes(2000), headers=PDF_TYPE)
    with LocalSite({"/large.pdf": large}) as site:
        [capture] = asyncio.run(capture_all({"/large.pdf": site.url("/large.pdf")})).values()
    assert (capture.pdf, capture.error) == (None, "the PDF is larger than 0 MB")


def test_a_screenshot_shows_a_tall_page_as_it_is_laid_out_in_the_window(captures):
    """Rows of a page taller than what Chromium draws in one piece, below an element that is as high as the window."""
    upper, lower = pictures(captures["/tall"])
    assert upper.size == lower.size == (1100, 8000)
    assert (upper.getpixel((900, 740)), upper.getpixel((900, 760))) == ((255, 0, 0), (0, 0, 128))  # the window ends at 750
    assert upper.getpixel((900, 7900)) == (7 * 16, 4 * 16, 128)    # row 71
    assert lower.getpixel((900, 7900)) == (7 * 16, 9 * 16, 128)    # row 151


def test_a_page_that_scrolls_inside_an_element_is_shown_whole(captures):
    [picture] = pictures(captures["/app"])
    assert picture.size == (1100, 3100)
    assert picture.getpixel((900, 3050)) == (14 * 16, 16, 128)  # row 30


def test_a_page_whose_tab_crashes_is_a_failure_at_once(chromium, monkeypatch):
    read = Tab.read

    async def read_while_the_tab_crashes(tab, **options):
        browser = await tab.page.context.new_cdp_session(tab.page)
        return (await asyncio.gather(read(tab, **options), browser.send("Page.crash")))[0]

    monkeypatch.setattr(Tab, "read", read_while_the_tab_crashes)
    begun = time.monotonic()
    with LocalSite(ROUTES) as site:
        [capture] = asyncio.run(capture_all({"/article": site.url("/article")})).values()
    assert capture.error == "Error: the tab crashed" and time.monotonic() - begun < 30


def test_a_picture_is_the_same_whatever_the_width_of_the_window(captures, chromium):
    async def capture_in_wide_window(url):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(channel="chromium")
            page = await browser.new_page(viewport={"width": 1700, "height": 800})
            await page.goto(url)
            return await Tab(page, await page.context.new_cdp_session(page)).read()

    with LocalSite(ROUTES) as site:
        [picture] = pictures(asyncio.run(capture_in_wide_window(site.url("/app"))))
    assert picture.size == pictures(captures["/app"])[0].size


def test_the_text_includes_shadow_roots(captures):
    assert captures["/components"].text.split() == "Text in a shadow root and in one inside".split()


def test_a_page_is_requested_once_by_a_browser_that_is_what_it_claims_to_be(site_and_captures):
    site, _ = site_and_captures
    requests = [headers for path, headers in site.requests if path == "/article"]
    assert len(requests) == 2  # one for "/article" and one for "/moved", which redirects to it
    [version] = re.findall(r" Chrome/(\d+)\.[\d.]+ Safari/[\d.]+$", requests[0]["User-Agent"])
    assert f'"Chromium";v="{version}"' in requests[0]["sec-ch-ua"]
    assert "headless" not in str(site.requests).lower()


def test_a_refused_page_is_requested_by_every_kind_of_browser(site_and_captures):
    """Two that ask for English as an ordinary browser does, whatever the computer's language, and one that sets it
    for the page, which "/refuses-ordinary-browsers" accepts."""
    site, _ = site_and_captures
    for path in ("/refuses-ordinary-browsers", "/forbidden-without-a-page"):
        languages = [headers["Accept-Language"] for requested, headers in site.requests if requested == path]
        assert languages == ["en-US,en;q=0.9", "en-US,en;q=0.9", "en-US"]


def test_a_capture_reports_the_url_it_ended_at(captures):
    article_url = captures["/article"].final_url
    assert article_url.endswith("/article")
    assert captures["/moved"].final_url == article_url
    assert captures["/forbidden"].final_url is None  # set only on success


@pytest.mark.parametrize("status, title, text, blocked", [
    (429, "Too Many Requests", "Too many requests", False),  # rate limited: an ordinary failure
    (403, "Example", "x" * 10_000, False),  # long page: content, whatever its status
    (200, "Just a moment...", "Checking your browser", True),
    (200, "Verifying your browser | OpenReview", "Complete the check below to continue", True),
    (200, "Reddit - Prove your humanity", "Complete the challenge below and let us know you're a real person.", True),
    (200, "Access Denied", "You don't have permission to access this page.", True),
    (200, "Access denied errors in SQL Server", "x" * 10_000, False),  # long article
    (200, "News", "Please enable JavaScript\n  and cookies to continue", True),
    (200, "Contact us", "This site is protected by reCAPTCHA and the Google Privacy Policy.", False),
    (None, "Home", "Welcome", False),
])
def test_detect_block(status, title, text, blocked):
    assert (detect_block(status, title, text) is not None) == blocked


# ------------------------------------------------------------------ retries, with a fake browser

class FakeContext:
    def __init__(self, close_seconds: float = 0.0):
        self.close_seconds = close_seconds
        self.closed = False

    async def close(self):
        await asyncio.sleep(self.close_seconds)
        self.closed = True


class FakeBrowser:
    def __init__(self, close_seconds: float = 0.0):
        self.connected = True
        self.close_seconds = close_seconds
        self.contexts: list[FakeContext] = []

    def is_connected(self) -> bool:
        return self.connected

    async def new_context(self, **kwargs):
        self.contexts.append(FakeContext(self.close_seconds))
        return self.contexts[-1]

    async def close(self):
        self.open_contexts_at_its_end = sum(not context.closed for context in self.contexts)
        self.connected = False


@pytest.fixture
def launched(monkeypatch) -> list[FakeBrowser]:
    """The browsers that were launched, which are fakes."""
    browsers = []

    async def launch(self):
        browsers.append(FakeBrowser(close_seconds=0.5))
        return browsers[-1]

    monkeypatch.setattr(page_info_retrieval._SharedBrowser, "_launch", launch)
    return browsers


def capture_with(capture_in, page_timeout: float = 30) -> Capture:
    """Capture a page in one attempt, in which ``capture_in`` replaces the page load."""
    manager = BatchBrowserManager(max_retries=1, page_timeout=page_timeout)
    manager._capture_in = capture_in
    return asyncio.run(manager.capture("https://example.com", LOGGER))


def test_closing_the_context_does_not_count_against_the_page_timeout(launched):
    async def capture_in(context, url, logger):
        await asyncio.sleep(0.2)
        return Capture(screenshot=[png()], text="text", status=200)

    assert capture_with(capture_in, page_timeout=0.5).ok
    assert [context.closed for context in launched[0].contexts] == [True]


def test_a_browser_ends_only_when_an_interrupted_capture_has_closed_its_page(launched):
    """What interrupts a crawl stops the browser at once: ``asyncio.gather()`` does not wait for the tasks that it cancels."""
    async def never_ends(context, url, logger):
        await asyncio.sleep(60)

    async def interrupt() -> None:
        manager = BatchBrowserManager(max_retries=1)
        manager._capture_in = never_ends
        capture = asyncio.create_task(manager.capture("https://example.com", LOGGER))
        while not (launched and launched[0].contexts):
            await asyncio.sleep(0.01)
        capture.cancel()
        await manager.stop()

    asyncio.run(interrupt())
    assert launched[0].open_contexts_at_its_end == 0


def test_an_attempt_the_browser_disconnected_during_is_repeated_once_without_counting(launched):
    async def disconnect_once(context, url, logger):
        if len(launched) == 1:
            launched[0].connected = False
            raise RuntimeError("Target page, context or browser has been closed")
        return Capture(screenshot=[png()], text="text", status=200)

    assert capture_with(disconnect_once).ok
    assert [len(browser.contexts) for browser in launched] == [1, 1]
    launched.clear()

    async def always_disconnect(context, url, logger):
        launched[-1].connected = False
        raise RuntimeError("Target page, context or browser has been closed")

    assert capture_with(always_disconnect).error == "RuntimeError: Target page, context or browser has been closed"
    assert len(launched) == 2


def test_a_page_refused_by_every_browser_is_a_refusal_and_other_failures_end_the_attempts(launched):
    async def refused(context, url, logger):
        return Capture(error="blocked: HTTP 403", blocked=True, status=403)

    capture = capture_with(refused)
    assert (capture.error, capture.blocked, len(launched)) == ("blocked: HTTP 403", True, 3)
    launched.clear()

    async def refused_once(context, url, logger):
        return await refused(context, url, logger) if len(launched) == 1 else Capture(error="the page is blank")

    capture = capture_with(refused_once)
    assert (capture.error, capture.blocked, len(launched)) == ("the page is blank", False, 2)
