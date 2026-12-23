"""Browser capture against a local server: what is captured, what is a failure, and what is a refusal."""
from __future__ import annotations

import asyncio
import gzip
import io
import logging
import re
from pathlib import Path

import pytest
from PIL import Image

from judging import pdf_bytes, png
from local_site import HTML, LocalSite, Route, unused_port_url
from mind2web2.utils import page_info_retrieval
from mind2web2.utils.page_info_retrieval import BatchBrowserManager, Capture, detect_block

LOGGER = logging.getLogger("test")

NAVIGATION_TIMEOUT = 8
"""Seconds; generous, so that a loaded machine still loads the local pages in time."""
CHALLENGE_SECONDS = 9
"""When the local bot check passes: later than a page with little text is captured (at most 8.6 s after it
loads), so that the capture shows the content only if it waits for the check."""

ARTICLE = ("<html><head><title>Article</title></head><body><h1>Mind2Web 2</h1>"
           + "<p>Agentic search systems are evaluated with rubric trees.</p>" * 80
           + "<p>Some sites ask you to verify you are a human.</p></body></html>").encode()


def challenge(handler) -> Route:
    """A bot check that passes by itself: a 403 page that, after :data:`CHALLENGE_SECONDS`, sets a
    cookie and reloads into the content."""
    if "passed=1" in (handler.headers.get("Cookie") or ""):
        return Route(body=ARTICLE)
    return Route(403, b"<html><head><title>Just a moment...</title></head><body>Checking your browser"
                      b"<script>setTimeout(() => { document.cookie = 'passed=1; path=/'; location.reload(); }, "
                      + str(CHALLENGE_SECONDS * 1000).encode() + b")</script></body></html>")


PDF = pdf_bytes("Findings of the paper")
PDF_TYPE = {"Content-Type": "application/pdf"}
ROWS = "".join(f"<div style='height:100px;background:rgb({i % 16 * 16},{i // 16 * 16},128)'>row {i}</div>"
               for i in range(200))


def html(body: str, title: str = "Page") -> Route:
    return Route(body=f"<!doctype html><title>{title}</title><body style='margin:0'>{body}</body>".encode())


OUTCOMES = {
    "/article": Route(body=ARTICLE),
    "/moved": Route(302, headers={"Location": "/article"}),
    "/forbidden": Route(403, b"<html><head><title>403 Forbidden</title></head><body>Forbidden</body></html>"),
    "/forbidden-without-a-page": Route(403),
    "/article-sent-with-403": Route(403, ARTICLE),
    "/challenge": Route(respond=challenge),
    "/robot-check": Route(body=b"<html><head><title>Robot or human?</title></head>"
                               b"<body>Activate and hold the button to confirm that you are human.</body></html>"),
    "/verifying": html("Complete the check below to continue", title="Verifying your browser | Site"),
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
ROUTES = OUTCOMES | PAPERS | LAYOUTS


def outcome(capture) -> dict:
    return {"ok": capture.ok, "blocked": capture.blocked, "status": capture.status,
            "error": capture.error.split(":")[0] if capture.error else None}


async def capture_all(urls: dict[str, str]) -> dict:
    async with BatchBrowserManager(max_retries=1, max_concurrent_pages=6,
                                   page_timeout=60, navigation_timeout=NAVIGATION_TIMEOUT) as browser:
        results = await asyncio.gather(*(browser.capture(url, LOGGER) for url in urls.values()))
    return dict(zip(urls, results))


@pytest.fixture(scope="module")
def site_and_captures(chromium):
    with LocalSite(ROUTES) as site:
        urls = {path: site.url(path) for path in ROUTES} | {"refused": unused_port_url()}
        return site, asyncio.run(capture_all(urls))


@pytest.fixture(scope="module")
def captures(site_and_captures):
    return site_and_captures[1]


def test_capture_outcomes(captures):
    assert {name: outcome(captures[name]) for name in [*OUTCOMES, "refused"]} == {
        "/article": {"ok": True, "blocked": False, "status": 200, "error": None},
        "/moved": {"ok": True, "blocked": False, "status": 200, "error": None},  # the redirect's target
        "/forbidden": {"ok": False, "blocked": True, "status": 403, "error": "blocked"},
        "/forbidden-without-a-page": {"ok": False, "blocked": True, "status": 403, "error": "blocked"},
        "/article-sent-with-403": {"ok": True, "blocked": False, "status": 403, "error": None},
        "/challenge": {"ok": True, "blocked": False, "status": 200, "error": None},  # passed while waited for
        "/robot-check": {"ok": False, "blocked": True, "status": 200, "error": "blocked"},
        "/verifying": {"ok": False, "blocked": True, "status": 200, "error": "blocked"},
        "/rate-limited": {"ok": False, "blocked": False, "status": 429, "error": "HTTP 429"},
        "/unavailable": {"ok": False, "blocked": False, "status": 503, "error": "HTTP 503"},
        "/article-sent-with-503": {"ok": True, "blocked": False, "status": 503, "error": None},
        "/missing": {"ok": True, "blocked": False, "status": 404, "error": None},  # captured as it renders
        "/missing-without-a-page": {"ok": False, "blocked": False, "status": 404, "error": "HTTP 404"},
        "/blank": {"ok": False, "blocked": False, "status": 200, "error": "the page is blank"},
        "/picture": {"ok": True, "blocked": False, "status": 200, "error": None},  # has no text either
        "/download": {"ok": False, "blocked": False, "status": 200, "error": "the URL serves a file that is not a PDF"},
        "/zip": {"ok": False, "blocked": False, "status": None, "error": "navigation failed"},
        "/starts-a-download": {"ok": True, "blocked": False, "status": 200, "error": None},
        "/hang": {"ok": False, "blocked": False, "status": None, "error": "navigation failed"},
        "refused": {"ok": False, "blocked": False, "status": None, "error": "navigation failed"},
    }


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


def test_the_text_includes_shadow_roots(captures):
    assert captures["/components"].text.split() == "Text in a shadow root and in one inside".split()


def test_a_page_is_requested_once_by_a_browser_that_is_what_it_claims_to_be(site_and_captures):
    site, _ = site_and_captures
    requests = [headers for path, headers in site.requests if path == "/article"]
    assert len(requests) == 2  # one for "/article" and one for "/moved", which redirects to it
    [version] = re.findall(r" Chrome/(\d+)\.[\d.]+ Safari/[\d.]+$", requests[0]["User-Agent"])
    assert f'"Chromium";v="{version}"' in requests[0]["sec-ch-ua"]
    assert "headless" not in str(requests).lower()


def test_the_extension_reads_a_page_with_the_same_scripts():
    extension = Path(__file__).parents[1] / "cache_manager_web" / "extension" / "background.js"
    for script in (page_info_retrieval._SCROLL_TO, page_info_retrieval._PAGE_HTML):
        assert script in extension.read_text(encoding="utf-8")


def test_a_capture_reports_the_url_it_ended_at(captures):
    article_url = captures["/article"].final_url
    assert article_url.endswith("/article")
    assert captures["/moved"].final_url == article_url
    assert captures["/forbidden"].final_url is None  # set only on success


@pytest.mark.parametrize("status, title, text, blocked", [
    (429, "Too Many Requests", "Too many requests", False),  # rate limited: an ordinary failure
    (403, "Example", "x" * 10_000, False),  # long page: content, whatever its status
    (200, "Just a moment...", "Checking your browser", True),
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
        self.connected = False


def fake_manager(capture_in, max_retries: int = 1, page_timeout: float = 30, close_seconds: float = 0.0):
    """A manager whose browsers are fakes, launched anew after each disconnect, and whose page loads run ``capture_in``."""
    manager = BatchBrowserManager(max_retries=max_retries, page_timeout=page_timeout)
    manager.launched = []

    async def start():
        if manager.browser is None:
            manager.browser = FakeBrowser(close_seconds)
            manager.launched.append(manager.browser)

    manager.start = start
    manager._capture_in = capture_in
    return manager


def test_closing_the_context_does_not_count_against_the_page_timeout():
    async def capture_in(context, url, logger):
        await asyncio.sleep(0.2)
        return Capture(screenshot=[png()], text="text", status=200)

    manager = fake_manager(capture_in, page_timeout=0.5, close_seconds=0.5)
    capture = asyncio.run(manager.capture("https://example.com", LOGGER))
    assert capture.ok
    assert [context.closed for context in manager.launched[0].contexts] == [True]


def test_an_attempt_the_browser_disconnected_during_is_repeated_once_without_counting():
    loads = []

    async def disconnect_once(context, url, logger):
        loads.append(manager.browser)
        if len(loads) == 1:
            manager.browser.connected = False
            raise RuntimeError("Target page, context or browser has been closed")
        return Capture(screenshot=[png()], text="text", status=200)

    manager = fake_manager(disconnect_once, max_retries=1)
    assert asyncio.run(manager.capture("https://example.com", LOGGER)).ok
    assert loads == manager.launched and len(loads) == 2

    async def always_disconnect(context, url, logger):
        manager.browser.connected = False
        raise RuntimeError("Target page, context or browser has been closed")

    manager = fake_manager(always_disconnect, max_retries=1)
    capture = asyncio.run(manager.capture("https://example.com", LOGGER))
    assert capture.error == "RuntimeError: Target page, context or browser has been closed"
    assert len(manager.launched) == 2
