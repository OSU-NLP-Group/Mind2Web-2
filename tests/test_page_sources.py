"""Where evaluation and the crawler get pages (the cache, failure records, PDF downloads, or the browser), and how
evaluation prepares a page for the judge.

Network calls go to a local server; the browser is replaced by a stub that
returns a scripted capture.
"""
from __future__ import annotations

import asyncio
import base64
import io

import pymupdf
import pytest
from PIL import Image
from pydantic import BaseModel

from judging import LOGGER, ScriptedJudge, on_judge, page_cache, page_loader, png
from local_site import LocalSite, Route
from mind2web2.api_tools import tool_pdf
from mind2web2.config import EvaluatorConfig
from mind2web2.crawl import cache_answers, crawl_one_page
from mind2web2.eval_toolkit import Extractor, empty_extraction
from mind2web2.pages import TRUNCATION_MARKER, Page, split_screenshot, truncate
from mind2web2.utils.cache_filesys import CacheFileSys
from mind2web2.utils.page_info_retrieval import Capture


def png_b64() -> str:
    return base64.b64encode(png()).decode()


def pdf_bytes(*pages: str, size: tuple[int, int] = (600, 800)) -> bytes:
    doc = pymupdf.open()
    for text in pages:
        doc.new_page(width=size[0], height=size[1]).insert_text((72, 72), text)
    data = doc.tobytes()
    doc.close()
    return data


def load(cache, url: str, browser=None, config: EvaluatorConfig | None = None) -> Page | None:
    """The page at ``url`` as a new page loader gives it to the judge."""
    return asyncio.run(page_loader(cache, browser or StubBrowser(Capture(error="must not be used")), config).load(url))


def images(page: Page) -> list[Image.Image]:
    return [Image.open(io.BytesIO(base64.b64decode(image))) for image in page.images]


class StubBrowser:
    """Returns ``result`` for every capture and records the URLs it was asked for."""

    def __init__(self, result: Capture):
        self.result = result
        self.urls: list[str] = []

    async def capture(self, url, logger):
        self.urls.append(url)
        return self.result


PAGES = {
    "/article": Route(body=b"<html><body>An article</body></html>"),
    "/paper": Route(body=pdf_bytes("Findings of the paper"), headers={"Content-Type": "application/pdf"}),
    "/landing.pdf": Route(body=b"<html><body>Log in to read this paper</body></html>"),
}
REDIRECTING_PAGES = PAGES | {"/paper-link.pdf": Route(302, headers={"Location": "/paper"})}


# ------------------------------------------------------------------ evaluation: where a page comes from

def test_evaluation_does_not_capture_a_url_whose_capture_failed(tmp_path):
    cache = CacheFileSys(str(tmp_path))
    cache.record_failure("https://example.com/blocked", "blocked: HTTP 403", blocked=True)
    browser = StubBrowser(Capture(screenshot_b64=png_b64(), text="must not be used"))
    assert load(cache, "https://example.com/blocked/", browser) is None
    assert browser.urls == []


class Laureates(BaseModel):
    university: str
    count: int
    names: list[str] = []


class Links(BaseModel):
    urls: list[str] = []


def test_extracting_from_an_unavailable_page_gives_empty_values(tmp_path):
    cache = CacheFileSys(str(tmp_path))
    cache.record_failure("https://example.com/laureates", "HTTP 503")
    judge = ScriptedJudge(AssertionError("the judge must not be called"))
    extractor = on_judge(Extractor, judge, cache, browser=StubBrowser(Capture(error="unused")))
    result = asyncio.run(extractor.extract("List the laureates", Laureates, "https://example.com/laureates"))
    assert (result.university, result.count, result.names) == (None, None, [])
    assert empty_extraction(Links) == Links()


def test_evaluation_records_a_failed_live_capture_and_does_not_retry_it(tmp_path):
    cache = CacheFileSys(str(tmp_path))
    browser = StubBrowser(Capture(error="navigation failed: net::ERR_CONNECTION_REFUSED"))
    with LocalSite(PAGES) as site:
        url = site.url("/article")
        assert load(cache, url, browser) is None
        assert load(cache, url, browser) is None
    assert browser.urls == [url]
    assert CacheFileSys(str(tmp_path)).failure(url)["reason"] == "navigation failed: net::ERR_CONNECTION_REFUSED"


def test_evaluation_stores_live_captures_and_pdf_downloads(tmp_path):
    cache = CacheFileSys(str(tmp_path))
    browser = StubBrowser(Capture(screenshot_b64=png_b64(), text="Live page", status=200))
    with LocalSite(PAGES) as site:
        urls = {path: site.url(path) for path in PAGES}
        article, paper, _ = (load(cache, url, browser) for url in urls.values())

    assert article.text == "Live page" and images(article)[0].format == "JPEG"
    assert "Findings of the paper" in paper.text
    reopened = CacheFileSys(str(tmp_path))
    assert {path: reopened.has(url) for path, url in urls.items()} == {
        "/article": "web", "/paper": "pdf", "/landing.pdf": "web"}
    assert browser.urls == [urls["/article"], urls["/landing.pdf"]]  # the fake PDF was loaded in the browser


def test_evaluation_stores_a_redirected_page_once_and_records_its_final_url(tmp_path):
    cache = CacheFileSys(str(tmp_path))
    final = "https://example.org/landed"
    browser = StubBrowser(Capture(screenshot_b64=png_b64(), text="Live page", status=200, final_url=final))
    with LocalSite(REDIRECTING_PAGES) as site:
        link, paper = site.url("/paper-link.pdf"), site.url("/paper")
        load(cache, "https://example.com/moved", browser)
        assert "Findings of the paper" in load(cache, link, browser).text

    reopened = CacheFileSys(str(tmp_path))
    assert reopened.get_all_urls() == ["https://example.com/moved", link]
    assert reopened.redirects() == {final: "https://example.com/moved", paper: link}
    # Evaluating the final URL uses the stored page without capturing it again
    assert load(reopened, final, browser).text == "Live page"
    assert browser.urls == ["https://example.com/moved"]


def test_concurrent_checks_of_a_page_capture_it_once(tmp_path, monkeypatch):
    browser = StubBrowser(Capture(screenshot_b64=png_b64(), text="Live page", status=200))
    loader = page_loader(CacheFileSys(str(tmp_path)), browser)

    async def main():
        return await asyncio.gather(*(loader.load(site.url("/article")) for _ in range(3)))

    with LocalSite(PAGES) as site:
        first, second, third = asyncio.run(main())
    assert first is second is third
    assert len(browser.urls) == 1


# ------------------------------------------------------------------ evaluation: what the judge sees of a page

def striped_png(width: int, height: int) -> bytes:
    """A red PNG whose bottom 500 rows are green, with a black band at rows 1950-1959."""
    image = Image.new("RGB", (width, height), (220, 0, 0))
    image.paste((0, 160, 0), (0, height - 500, width, height))
    image.paste((0, 0, 0), (0, 1950, width, 1960))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def test_a_long_screenshot_is_split_into_overlapping_parts_of_at_most_1100_by_2000_pixels(tmp_path):
    cache = CacheFileSys(str(tmp_path))
    sizes = {"tiny": (1000, 1500), "short": (1000, 3000), "wide": (1400, 9000), "long": (1000, 12000)}
    for name, size in sizes.items():
        cache.put_web(f"https://example.com/{name}", "text", striped_png(*size))
    cache.put_pdf("https://example.com/poster.pdf", pdf_bytes("A poster", size=(600, 4000)))
    pages = {name: load(cache, f"https://example.com/{name}") for name in [*sizes, "poster.pdf"]}

    assert {name: (page.split, [image.size for image in images(page)]) for name, page in pages.items()} == {
        "tiny": (False, [(1000, 1500)]),
        "short": (True, [(1000, 2000), (1000, 1100)]),                       # rows 0-2000, 1900-3000
        "wide": (True, [(1100, 2000)] * 3 + [(1100, 1371)]),                 # scaled to 1100 x 7071
        "long": (True, [(1000, 2000)] * 5),                                  # rows 0-9600 of 12000
        "poster.pdf": (True, [(1100, 2000)] * 3 + [(1100, 1634)]),           # rendered at 1100 x 7334
    }
    top, bottom = images(pages["short"])
    # The overlap: the black band at rows 1950-1959 is in both parts
    assert top.getpixel((500, 1955))[0] < 60 and bottom.getpixel((500, 55))[0] < 60
    # The short screenshot is complete (its green bottom arrives); the long one loses rows below 9600
    assert bottom.getpixel((500, 1099))[1] > 100
    assert images(pages["long"])[4].getpixel((500, 1999))[1] < 60


def test_split_screenshot_makes_at_most_max_parts():
    image = Image.new("RGB", (10, 100))
    assert [part.height for part in split_screenshot(image, 40, 10, 5)] == [40, 40, 40]   # 0-40, 30-70, 60-100
    assert [part.height for part in split_screenshot(image, 40, 10, 2)] == [40, 40]
    [whole] = split_screenshot(image, 100, 10, 5)
    assert whole.size == image.size


def test_a_screenshot_that_cannot_be_decoded_is_left_out(tmp_path):
    cache = page_cache(tmp_path, "https://example.com/a")
    [stored] = tmp_path.glob("*.jpg")
    stored.write_bytes(b"not an image")
    assert load(cache, "https://example.com/a") == Page("https://example.com/a", "Page text")


@pytest.mark.parametrize("text, cut", [
    ("short\n\ntext", "short\n\ntext"),
    ("x" * 13, "x" * 12 + TRUNCATION_MARKER),
    ("第一行\n第二行", "第一行\n" + TRUNCATION_MARKER),   # 12 bytes end within the next character
    ("a \ud800 b", "a ? b"),                             # a lone surrogate, which some PDFs yield
])
def test_text_is_cut_off_after_a_number_of_bytes(text, cut):
    assert truncate(text, 12) == cut


def test_the_judge_sees_the_text_and_an_image_of_every_page_of_a_pdf(tmp_path):
    cache = CacheFileSys(str(tmp_path))
    cache.put_pdf("https://example.com/a.pdf", pdf_bytes("First page", "Second page"))
    page = load(cache, "https://example.com/a.pdf")
    assert page.text.index("First page") < page.text.index("Second page")
    assert [image.size for image in images(page)] == [(1100, 1467)] * 2 and not page.split


def test_a_long_pdf_is_cut_off(tmp_path, monkeypatch):
    monkeypatch.setattr(tool_pdf, "MAX_IMAGE_PAGES", 2)
    cache = CacheFileSys(str(tmp_path))
    cache.put_pdf("https://example.com/a.pdf", pdf_bytes(*(f"Page {number} of the report" for number in range(9))))
    page = load(cache, "https://example.com/a.pdf", config=EvaluatorConfig(max_text_bytes=90))
    assert page.text.startswith("Page 0") and page.text.endswith(TRUNCATION_MARKER)
    assert len(page.images) == 2


@pytest.mark.parametrize("data", [b"%PDF-1.4 truncated", b"<html>not a PDF</html>"])
def test_a_pdf_that_cannot_be_read_is_an_unavailable_page(tmp_path, data):
    cache = CacheFileSys(str(tmp_path))
    cache.put_pdf("https://example.com/a.pdf", data)
    assert load(cache, "https://example.com/a.pdf") is None


# ------------------------------------------------------------------ crawler

def crawl(cache: CacheFileSys, browser: StubBrowser, url: str, retry_failed: bool = False) -> str:
    return asyncio.run(crawl_one_page(url, cache, browser, LOGGER, retry_failed=retry_failed))


def test_crawler_records_failures_and_retries_them_only_when_asked(tmp_path):
    cache = CacheFileSys(str(tmp_path))
    with LocalSite(PAGES) as site:
        url = site.url("/article")
        assert crawl(cache, StubBrowser(Capture(error="blocked: HTTP 403", blocked=True, status=403)), url) == "blocked"
        record = cache.failure(url)
        assert (record["reason"], record["blocked"]) == ("blocked: HTTP 403", True)

        browser = StubBrowser(Capture(screenshot_b64=png_b64(), text="Captured on retry"))
        assert crawl(cache, browser, url) == "skipped"
        assert browser.urls == [] and cache.has(url) is None
        assert crawl(cache, browser, url, retry_failed=True) == "stored"
        assert crawl(cache, browser, url) == "cached"
    assert browser.urls == [url]
    assert cache.get_web(url, get_screenshot=False)[0] == "Captured on retry"
    assert cache.failure(url) is None


def test_crawler_downloads_pdfs_and_loads_fake_pdfs_in_the_browser(tmp_path):
    cache = CacheFileSys(str(tmp_path))
    browser = StubBrowser(Capture(screenshot_b64=png_b64(), text="Log in to read this paper"))
    with LocalSite(PAGES) as site:
        paper, landing = site.url("/paper"), site.url("/landing.pdf")
        crawl(cache, browser, paper)
        crawl(cache, browser, landing)
    assert (cache.has(paper), cache.has(landing)) == ("pdf", "web")
    assert browser.urls == [landing]


def test_crawler_retries_failures_of_the_run_once_but_not_refusals(tmp_path):
    calls: dict[str, int] = {}

    class ScriptedBrowser:
        """Fails "/article" once, always refuses "/forbidden", and captures everything else."""

        async def capture(self, url, logger):
            calls[url] = calls.get(url, 0) + 1
            if url.endswith("/forbidden"):
                return Capture(error="blocked: HTTP 403", blocked=True, status=403)
            if url.endswith("/article") and calls[url] == 1:
                return Capture(error="navigation failed: no response within 30s")
            return Capture(screenshot_b64=png_b64(), text=f"Page at {url}")

    with LocalSite(PAGES) as site:
        urls = [site.url(path) for path in ("/article", "/forbidden", "/other")]
        answer_dir = tmp_path / "answers" / "agent" / "task"
        answer_dir.mkdir(parents=True)
        (answer_dir / "answer_1.md").write_text("\n".join(urls))
        [report] = asyncio.run(cache_answers(
            "agent", ["task"], answers_root=tmp_path / "answers", cache_root=tmp_path / "cache",
            browser=ScriptedBrowser(), logger=LOGGER, show_progress=False))

    cache = CacheFileSys(str(tmp_path / "cache" / "agent" / "task"))
    assert [cache.has(url) for url in urls] == ["web", None, "web"]
    assert cache.failure(urls[1])["attempts"] == 1
    assert calls == {urls[0]: 2, urls[1]: 1, urls[2]: 1}
    assert (report.urls, dict(report.outcomes)) == (3, {"stored": 2, "blocked": 1})
    assert cache.failure(urls[1])["reason"] == "blocked: HTTP 403"


# ------------------------------------------------------------------ evaluation and crawler

def test_cache_writes_run_outside_the_event_loop(tmp_path, monkeypatch):
    """Every cache write takes a lock and fsyncs, so it runs in a worker thread,
    not on the event loop, where it would stall the captures in progress."""
    on_event_loop = []
    index_lock = CacheFileSys._index_lock

    def recording_index_lock(self):
        try:
            asyncio.get_running_loop()
            on_event_loop.append(True)
        except RuntimeError:  # no event loop runs in this thread
            on_event_loop.append(False)
        return index_lock(self)

    monkeypatch.setattr(CacheFileSys, "_index_lock", recording_index_lock)
    cache = CacheFileSys(str(tmp_path))
    failing = StubBrowser(Capture(error="HTTP 503", status=503))
    capturing = StubBrowser(Capture(screenshot_b64=png_b64(), text="Live page", status=200))
    with LocalSite(PAGES) as site:
        load(cache, site.url("/article"), failing)
        load(cache, site.url("/landing.pdf"), capturing)
        load(cache, site.url("/paper"), capturing)
        assert crawl(cache, failing, site.url("/article?crawled")) == "failed"
        assert crawl(cache, capturing, site.url("/article?captured")) == "stored"
    assert on_event_loop == [False] * 5


def test_the_crawler_stores_a_redirected_page_once_and_finds_it_by_its_final_url(tmp_path):
    cache = CacheFileSys(str(tmp_path))
    final = "https://example.org/landed"
    browser = StubBrowser(Capture(screenshot_b64=png_b64(), text="Landed", status=200, final_url=final))
    assert crawl(cache, browser, "https://example.com/moved") == "stored"
    assert crawl(cache, browser, final) == "cached"  # not captured again
    with LocalSite(REDIRECTING_PAGES) as site:
        assert crawl(cache, browser, site.url("/paper-link.pdf")) == "stored"
        assert crawl(cache, browser, site.url("/paper")) == "cached"
        link, paper = site.url("/paper-link.pdf"), site.url("/paper")

    assert browser.urls == ["https://example.com/moved"]
    assert CacheFileSys(str(tmp_path)).redirects() == {final: "https://example.com/moved", paper: link}
