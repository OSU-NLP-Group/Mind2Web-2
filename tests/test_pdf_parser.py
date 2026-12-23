"""PDF detection, download, and reading (network calls go to a local server)."""
import asyncio
import time

import pymupdf
import pytest

from local_site import LocalSite, Route
from mind2web2.api_tools import tool_pdf
from mind2web2.api_tools.tool_pdf import download_pdf, is_pdf, pdf_pages


def _make_pdf(pages: list[str]) -> bytes:
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        page.insert_text((72, 72), text)
    data = doc.tobytes()
    doc.close()
    return data


def test_the_pages_of_a_pdf_are_read_in_order_with_images_of_the_first_ones(monkeypatch):
    monkeypatch.setattr(tool_pdf, "MAX_IMAGE_PAGES", 2)
    monkeypatch.setattr(tool_pdf, "MAX_PAGES", 3)
    pages = list(pdf_pages(_make_pdf(["First page about Mind2Web", "Second", "Third", "Fourth"]), width=500))
    assert [text.strip() for text, _ in pages] == ["First page about Mind2Web", "Second", "Third"]
    assert [image and image.width for _, image in pages] == [500, 500, None]


@pytest.mark.parametrize("data", [b"<html>not a pdf</html>", b"%PDF-1.4 truncated"])
def test_reading_something_else_raises_an_error(data):
    with pytest.raises(Exception):
        list(pdf_pages(data, width=500))


def test_detection_and_download_check_what_the_server_returns():
    pdf = _make_pdf(["A paper"])
    routes = {
        "/paper": Route(body=pdf, headers={"Content-Type": "application/pdf"}),
        "/blob": Route(body=pdf, headers={"Content-Type": "application/octet-stream"}),
        "/landing.pdf": Route(body=b"<html><body>Log in to read this paper</body></html>"),
        "/article": Route(body=b"<html><body>An article</body></html>"),
        "/link.pdf": Route(302, headers={"Location": "/paper"}),
    }

    async def check(site: LocalSite):
        return {path: (await is_pdf(site.url(path)), await download_pdf(site.url(path)))
                for path in [*routes, "/gone.pdf"]}

    with LocalSite(routes) as site:
        paper = (pdf, site.url("/paper"))
        assert asyncio.run(check(site)) == {
            "/paper": (True, paper),                      # PDF content type
            "/blob": (True, (pdf, site.url("/blob"))),    # %PDF- signature
            "/landing.pdf": (True, None),                 # looks like a PDF, but the download is HTML
            "/article": (False, None),
            "/link.pdf": (True, paper),                   # redirected to /paper
            "/gone.pdf": (True, None),                    # 404
        }


def test_detection_gives_up_after_its_timeout_without_blocking_the_event_loop():
    """A blocking download would stall the event loop until the timeout or the server's answer.

    The limits sit halfway between what a working probe takes and what a
    blocking one would, so that a loaded machine still passes.
    """
    timeout, server_delay = 2.0, 8.0

    async def run(url: str):
        gaps, last = [], time.monotonic()

        async def ticker():
            nonlocal last
            while True:
                await asyncio.sleep(0.02)
                now = time.monotonic()
                gaps.append(now - last)
                last = now

        tick = asyncio.create_task(ticker())
        start = time.monotonic()
        result = await is_pdf(url, timeout=timeout)
        elapsed = time.monotonic() - start
        tick.cancel()
        return result, elapsed, max(gaps)

    with LocalSite({"/slow": Route(body=b"late", delay=server_delay)}) as site:
        result, elapsed, max_gap = asyncio.run(run(site.url("/slow")))
    assert result is False
    assert elapsed < (timeout + server_delay) / 2  # gave up at the timeout, not at the server's answer
    assert max_gap < timeout / 2  # the event loop kept running while the probe waited
