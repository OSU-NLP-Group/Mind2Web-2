"""Where evaluation and the crawler get pages (the cache, failure records, or the browser), and how evaluation
prepares a page for the judge.

The browser is replaced by a stub that returns a scripted capture.
"""
from __future__ import annotations

import asyncio
import base64
import io
from dataclasses import replace

import pytest
from PIL import Image
from pydantic import BaseModel

from judging import LOGGER, ScriptedJudge, on_judge, page_cache, page_loader, pdf_bytes, png
from mind2web2.config import EvaluatorConfig
from mind2web2.crawl import cache_answers, capture_page
from mind2web2.eval_toolkit import Extractor, empty_extraction
from mind2web2.pages import TRUNCATION_MARKER, Page, split_screenshot, truncate
from mind2web2.utils import pdf
from mind2web2.utils.cache_filesys import CacheFileSys
from mind2web2.utils.page_info_retrieval import Capture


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


LIVE = Capture(screenshot=[png()], text="Live page", status=200)
ARTICLE, PAPER = "https://example.com/article", "https://example.com/paper"


# ------------------------------------------------------------------ evaluation: where a page comes from

def test_evaluation_does_not_capture_a_url_whose_capture_failed(tmp_path):
    cache = CacheFileSys(tmp_path)
    cache.record_failure("https://example.com/blocked", "blocked: HTTP 403", blocked=True)
    browser = StubBrowser(LIVE)
    assert load(cache, "https://example.com/blocked/", browser) is None
    assert browser.urls == []


class Laureates(BaseModel):
    university: str
    count: int
    names: list[str] = []


class Links(BaseModel):
    urls: list[str] = []


def test_extracting_from_an_unavailable_page_gives_empty_values(tmp_path):
    cache = CacheFileSys(tmp_path)
    cache.record_failure("https://example.com/laureates", "HTTP 503")
    judge = ScriptedJudge(AssertionError("the judge must not be called"))
    extractor = on_judge(Extractor, judge, cache, browser=StubBrowser(Capture(error="unused")))
    result = asyncio.run(extractor.extract("List the laureates", Laureates, "https://example.com/laureates"))
    assert (result.university, result.count, result.names) == (None, None, [])
    assert empty_extraction(Links) == Links()


def test_evaluation_records_a_failed_live_capture_and_does_not_retry_it(tmp_path):
    cache = CacheFileSys(tmp_path)
    browser = StubBrowser(Capture(error="navigation failed: net::ERR_CONNECTION_REFUSED"))
    assert load(cache, ARTICLE, browser) is None
    assert load(cache, ARTICLE, browser) is None
    assert browser.urls == [ARTICLE]
    assert CacheFileSys(tmp_path).lookup(ARTICLE).reason == "navigation failed: net::ERR_CONNECTION_REFUSED"


def test_evaluation_stores_what_it_captures_live_with_the_url_it_ended_at(tmp_path):
    cache = CacheFileSys(tmp_path)
    final = "https://example.org/landed"
    page = StubBrowser(replace(LIVE, final_url=final))
    article = load(cache, ARTICLE, page)
    assert article.text == "Live page" and images(article)[0].format == "JPEG"
    paper = load(cache, PAPER, StubBrowser(Capture(pdf=pdf_bytes("Findings of the paper"), final_url=PAPER + ".pdf")))
    assert "Findings of the paper" in paper.text

    reopened = CacheFileSys(tmp_path)
    assert {entry.url: (entry.type, entry.final_url) for entry in reopened.entries()} == {
        ARTICLE: ("web", final), PAPER: ("pdf", PAPER + ".pdf")}
    assert load(reopened, final, page).text == "Live page"  # the stored page, not captured again
    assert page.urls == [ARTICLE]


def test_concurrent_checks_of_a_page_capture_it_once(tmp_path):
    browser = StubBrowser(LIVE)
    loader = page_loader(CacheFileSys(tmp_path), browser)

    async def main():
        return await asyncio.gather(*(loader.load(ARTICLE) for _ in range(3)))

    first, second, third = asyncio.run(main())
    assert first is second is third
    assert browser.urls == [ARTICLE]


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
    cache = CacheFileSys(tmp_path)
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


def test_the_pages_of_a_pdf_are_read_in_order_with_images_of_the_first_ones(monkeypatch):
    monkeypatch.setattr(pdf, "MAX_IMAGE_PAGES", 2)
    monkeypatch.setattr(pdf, "MAX_PAGES", 3)
    pages = list(pdf.pdf_pages(pdf_bytes("First", "Second", "Third", "Fourth"), width=500))
    assert [text.strip() for text, _ in pages] == ["First", "Second", "Third"]
    assert [image and image.width for _, image in pages] == [500, 500, None]


def test_the_judge_sees_the_text_and_an_image_of_every_page_of_a_pdf(tmp_path):
    cache = CacheFileSys(tmp_path)
    cache.put_pdf("https://example.com/a.pdf", pdf_bytes("First page", "Second page"))
    page = load(cache, "https://example.com/a.pdf")
    assert page.text.index("First page") < page.text.index("Second page")
    assert [image.size for image in images(page)] == [(1100, 1467)] * 2 and not page.split


def test_a_long_pdf_is_cut_off(tmp_path, monkeypatch):
    monkeypatch.setattr(pdf, "MAX_IMAGE_PAGES", 2)
    cache = CacheFileSys(tmp_path)
    cache.put_pdf("https://example.com/a.pdf", pdf_bytes(*(f"Page {number} of the report" for number in range(9))))
    page = load(cache, "https://example.com/a.pdf", config=EvaluatorConfig(max_text_bytes=90))
    assert page.text.startswith("Page 0") and page.text.endswith(TRUNCATION_MARKER)
    assert len(page.images) == 2


@pytest.mark.parametrize("data", [b"%PDF-1.4 truncated", b"<html>not a PDF</html>"])
def test_a_pdf_that_cannot_be_read_is_an_unavailable_page(tmp_path, data):
    cache = CacheFileSys(tmp_path)
    cache.put_pdf("https://example.com/a.pdf", data)
    assert load(cache, "https://example.com/a.pdf") is None


# ------------------------------------------------------------------ crawler

class ScriptedBrowser:
    """Fails for each URL with its ``failures`` in turn, then captures it."""

    def __init__(self, failures: dict[str, list[Capture]]):
        self.failures = failures
        self.urls: list[str] = []

    async def capture(self, url, logger):
        self.urls.append(url)
        return self.failures[url].pop(0) if self.failures.get(url) else LIVE


def test_a_crawl_tries_each_page_that_failed_once_more(tmp_path):
    refusal, no_answer = Capture(error="blocked: HTTP 403", blocked=True, status=403), Capture(error="no response")
    slow, moody, closed, other = (f"https://example.com/{name}" for name in ("slow", "moody", "closed", "other"))
    browser = ScriptedBrowser({slow: [no_answer], moody: [refusal], closed: [refusal] * 9})
    answer_dir = tmp_path / "answers" / "agent" / "task"
    answer_dir.mkdir(parents=True)
    (answer_dir / "answer_1.md").write_text("\n".join([slow, moody, closed, other]))
    [report] = asyncio.run(cache_answers(
        "agent", ["task"], answers_root=tmp_path / "answers", cache_root=tmp_path / "cache",
        browser=browser, logger=LOGGER, show_progress=False))

    first, again = browser.urls[:4], browser.urls[4:]  # each in any order, since pages are captured at the same time
    assert (sorted(first), sorted(again)) == (sorted([slow, moody, closed, other]), sorted([slow, moody, closed]))
    assert (report.urls, dict(report.outcomes)) == (4, {"stored": 3, "blocked": 1})
    refused = CacheFileSys(tmp_path / "cache" / "agent" / "task").lookup(closed)
    assert (refused.reason, refused.attempts) == ("blocked: HTTP 403", 2)


def test_what_arxiv_refuses_is_captured_from_its_site_for_programs(tmp_path):
    paper = "https://arxiv.org/pdf/2506.21506"
    browser = ScriptedBrowser({paper: [Capture(error="blocked: HTTP 403", blocked=True)]})
    entry = asyncio.run(capture_page([paper], CacheFileSys(tmp_path), browser, LOGGER))
    assert (entry.url, entry.type) == (paper, "web")
    assert browser.urls == [paper, "https://export.arxiv.org/pdf/2506.21506"]


# ------------------------------------------------------------------ evaluation and crawler

def test_cache_writes_run_outside_the_event_loop(tmp_path, monkeypatch):
    """Every cache write takes a lock and fsyncs, so it runs in a worker thread,
    not on the event loop, where it would stall the captures in progress."""
    on_event_loop = []
    exclusive = CacheFileSys._exclusive

    def recording(self):
        try:
            asyncio.get_running_loop()
            on_event_loop.append(True)
        except RuntimeError:  # no event loop runs in this thread
            on_event_loop.append(False)
        return exclusive(self)

    monkeypatch.setattr(CacheFileSys, "_exclusive", recording)
    cache = CacheFileSys(tmp_path)
    load(cache, "https://example.com/unavailable", StubBrowser(Capture(error="HTTP 503", status=503)))
    load(cache, ARTICLE, StubBrowser(LIVE))
    load(cache, PAPER, StubBrowser(Capture(pdf=pdf_bytes("A paper"))))
    assert on_event_loop == [False] * 3
