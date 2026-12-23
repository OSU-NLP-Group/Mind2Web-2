"""CacheFileSys: what a lookup finds, what a change writes and deletes, and writers that share a task."""
from __future__ import annotations

import hashlib
import io
import json
import logging
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

import pytest
from PIL import Image

from judging import png
from mind2web2.utils.cache_filesys import CacheFileSys

PAGE, FINAL = "https://example.com/start", "https://example.org/Final"


def index_on_disk(task_dir: Path) -> dict:
    return json.loads((task_dir / "index.json").read_text(encoding="utf-8"))


def files(task_dir: Path) -> list[str]:
    """The extensions of the task's content files."""
    return sorted(path.suffix for path in task_dir.iterdir() if path.name != "index.json")


# ------------------------------------------------------------------ lookup

def test_stored_pages_are_found_by_a_new_instance_in_any_spelling(tmp_path):
    cache = CacheFileSys(tmp_path / "agent" / "task")
    assert cache.lookup(PAGE) is None and not (tmp_path / "agent").exists()  # created by the first change
    cache.put_web(PAGE + "/", "the page", png())
    cache.put_pdf("https://example.com/paper.pdf", b"%PDF-1.4")

    cache = CacheFileSys(tmp_path / "agent" / "task")
    page = cache.lookup("http://www.example.com/start?utm_source=chatgpt.com#top")
    assert (page.url, page.type, cache.text(page)) == (PAGE + "/", "web", "the page")
    assert Image.open(io.BytesIO(cache.screenshot(page))).format == "JPEG"
    paper = cache.lookup("https://example.com/paper.pdf")
    assert (paper.type, cache.pdf(paper)) == ("pdf", b"%PDF-1.4")
    assert cache.lookup("https://example.com/other") is None


def test_a_redirected_page_is_stored_once_and_found_by_its_final_url(tmp_path):
    cache = CacheFileSys(tmp_path)
    cache.put_web(PAGE, "redirected", png(), final_url=FINAL)
    for reader in (cache, CacheFileSys(tmp_path)):
        assert reader.lookup("http://www.example.org/Final/").url == PAGE
        assert reader.lookup("https://example.org/final") is None  # letter case can select another page
        assert reader.entry(FINAL) is None and len(reader.entries()) == 1

    cache.record_failure(FINAL, "HTTP 503")
    assert cache.lookup(FINAL).url == PAGE  # a page that ended there says more than a failure
    cache.put_web(FINAL, "captured itself", png())
    assert cache.text(cache.lookup(FINAL)) == "captured itself"
    assert cache.text(cache.lookup(PAGE)) == "redirected"


@pytest.mark.parametrize("final_url", [None, "", PAGE, "http://www.example.com/start/", PAGE + "?utm_source=x",
                                       "about:blank", "chrome-error://chromewebdata/"])
def test_no_redirect_is_recorded_to_the_same_page_or_to_none(tmp_path, final_url):
    assert CacheFileSys(tmp_path).put_pdf(PAGE, b"%PDF-1.4", final_url=final_url).final_url == ""


def test_a_failure_is_found_until_the_page_is_stored(tmp_path):
    cache = CacheFileSys(tmp_path)
    cache.record_failure(PAGE, "HTTP 503")
    failure = cache.record_failure(PAGE + "/", "blocked: HTTP 403", blocked=True)
    assert cache.lookup(PAGE) == failure
    assert (failure.reason, failure.blocked, failure.attempts, failure.stored) == ("blocked: HTTP 403", True, 2, False)

    page = CacheFileSys(tmp_path).put_web(PAGE, "captured by hand", png())
    assert cache.lookup(PAGE) == page
    assert cache.record_failure(PAGE, "timed out") == page  # by a crawl that started before


def test_a_stored_page_whose_files_are_missing_is_captured_again(tmp_path, caplog):
    cache = CacheFileSys(tmp_path)
    cache.put_web(PAGE, "the page", png())
    next(tmp_path.glob("*.jpg")).unlink()
    with caplog.at_level(logging.WARNING):
        assert cache.lookup(PAGE) is None
    assert f"files of {PAGE} are missing" in caplog.text
    assert cache.record_failure(PAGE, "HTTP 404").type == "failed"


# ------------------------------------------------------------------ changes

def test_what_a_person_asks_for_and_decides_is_kept_with_the_page(tmp_path):
    cache = CacheFileSys(tmp_path)
    cache.put_web(PAGE, "the page", png())
    assert cache.set_review(PAGE, "ok").review == "ok"
    assert CacheFileSys(tmp_path).lookup(PAGE).review == "ok"

    moved = cache.rename(PAGE, FINAL)
    assert (moved.url, moved.review, cache.text(cache.lookup(FINAL))) == (FINAL, "ok", "the page")
    assert cache.lookup(PAGE) is None
    cache.record_failure(PAGE, "HTTP 503")
    with pytest.raises(ValueError, match="already has an entry"):
        cache.rename(FINAL, PAGE)
    assert cache.rename(PAGE, "https://example.com/right").type == "pending"  # the failure was the old URL's

    assert cache.set_pending(FINAL).type == "pending"
    assert cache.lookup(FINAL) is None and cache.entry(FINAL).review == ""  # evaluation captures it
    assert files(tmp_path) == []
    assert cache.remove(FINAL) and not cache.remove(FINAL)
    assert [entry.url for entry in cache.entries()] == ["https://example.com/right"]


def test_files_are_deleted_once_no_page_has_them(tmp_path):
    cache = CacheFileSys(tmp_path)
    cache.put_web(PAGE, "html", png())
    cache.put_web(FINAL, "html", png())  # the same content
    assert files(tmp_path) == [".jpg", ".txt"]
    cache.put_pdf(PAGE, b"%PDF-1.4")
    assert files(tmp_path) == [".jpg", ".pdf", ".txt"]
    cache.remove(FINAL)
    assert files(tmp_path) == [".pdf"]


def test_an_entrys_version_tells_captures_apart(tmp_path):
    cache = CacheFileSys(tmp_path)
    first = cache.put_web(PAGE, "text", png())
    assert cache.put_web(PAGE, "text", png()).version == cache.set_review(PAGE, "ok").version == first.version
    others = [cache.put_web(PAGE, "other text", png()), cache.put_web(PAGE, "text", png(color=(0, 0, 9))),
              cache.put_pdf(PAGE, b"%PDF-1.4"), cache.set_pending(PAGE), cache.record_failure(PAGE, "HTTP 503")]
    assert len({first.version, *(entry.version for entry in others)}) == 6


def test_the_parts_of_a_screenshot_are_stored_as_one_jpeg_with_transparency_on_white(tmp_path):
    transparent = io.BytesIO()
    Image.new("RGBA", (40, 30), (0, 0, 0, 0)).save(transparent, format="PNG")
    cache = CacheFileSys(tmp_path)
    page = cache.put_web(PAGE, "text", transparent.getvalue(), png(40, 20, color=(0, 0, 255)))
    with Image.open(io.BytesIO(cache.screenshot(page))) as image:
        assert (image.format, image.size) == ("JPEG", (40, 50))
        assert image.getpixel((20, 10)) == (255, 255, 255) and image.getpixel((20, 45))[2] > 200


def test_a_page_is_not_stored_without_a_readable_screenshot(tmp_path):
    cache = CacheFileSys(tmp_path)
    for screenshot in ([b"not an image"], []):
        with pytest.raises(ValueError):
            cache.put_web(PAGE, "text", *screenshot)
    assert cache.entries() == []


# ------------------------------------------------------------------ the index file

def test_an_index_that_maps_urls_to_content_types_is_read_and_converted_by_the_first_change(tmp_path):
    """Such indexes name a page by its percent-decoded URL and its files by the MD5 digest of that."""
    index = {"https://www.example.com/a b": "web", "https://example.com/search?q=C#": "web",
             "https://example.com/paper.pdf": "pdf"}
    for url, content_type in index.items():
        name = hashlib.md5(url.encode()).hexdigest()
        if content_type == "web":
            (tmp_path / f"{name}.txt").write_text(f"text of {url}")
            (tmp_path / f"{name}.jpg").write_bytes(png())
        else:
            (tmp_path / f"{name}.pdf").write_bytes(b"%PDF-1.4")
    (tmp_path / "index.json").write_text(json.dumps(index))

    def check(cache):
        assert cache.text(cache.lookup("https://example.com/a%20b")) == "text of https://www.example.com/a b"
        assert cache.text(cache.lookup("https://example.com/search?q=C%23")) == "text of https://example.com/search?q=C#"
        assert cache.lookup("https://example.com/search?q=C") is None
        assert cache.pdf(cache.lookup("https://example.com/paper.pdf")) == b"%PDF-1.4"

    cache = CacheFileSys(tmp_path)
    check(cache)
    cache.record_failure("https://example.com/new", "HTTP 503")
    assert all(isinstance(entry, dict) for entry in index_on_disk(tmp_path).values())
    check(CacheFileSys(tmp_path))


def test_an_index_that_cannot_be_read_is_an_error_and_stays_as_it_is(tmp_path):
    cache = CacheFileSys(tmp_path)
    cache.put_web(PAGE, "the page", png())
    before = files(tmp_path)
    for broken in ("{not json", "[]", '{"https://example.com/a": "mhtml"}', '{"https://example.com/a": {"kind": "web"}}'):
        (tmp_path / "index.json").write_text(broken)
        with pytest.raises(ValueError, match="restore it, or delete it"):
            CacheFileSys(tmp_path)
        for change in (lambda: cache.put_web(FINAL, "new", png()), lambda: cache.remove(PAGE)):
            with pytest.raises(ValueError, match="Cannot read"):
                change()
        assert (tmp_path / "index.json").read_text() == broken and files(tmp_path) == before


def test_instances_of_one_task_see_each_others_changes(tmp_path):
    crawler, manager = CacheFileSys(tmp_path), CacheFileSys(tmp_path)
    crawler.put_web(PAGE, "crawled", png())
    assert manager.text(manager.lookup(PAGE)) == "crawled"
    manager.put_web(FINAL, "by hand", png())
    crawler.set_review(PAGE, "ok")
    manager.remove(PAGE)
    assert [entry.url for entry in crawler.entries()] == [FINAL]


def _store_pages(task_dir: str, worker: int, count: int) -> None:
    cache = CacheFileSys(task_dir)
    for i in range(count):
        cache.put_pdf(f"https://example.com/{worker}/{i}.pdf", b"%PDF")


def test_processes_that_share_a_task_lose_no_entries(tmp_path):
    with ProcessPoolExecutor(max_workers=4) as pool:
        list(pool.map(_store_pages, [str(tmp_path)] * 4, range(4), [40] * 4))
    assert len(CacheFileSys(tmp_path).entries()) == 160


def test_threads_that_change_one_page_leave_its_entry_and_files_consistent(tmp_path):
    cache = CacheFileSys(tmp_path)

    def store(i: int) -> None:
        if i % 2:
            cache.put_pdf(PAGE, b"%PDF " + str(i).encode())
        else:
            cache.put_web(PAGE, f"html {i}", png())
        assert cache.lookup(PAGE) is not None

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(store, range(200)))
    assert files(tmp_path) == ([".jpg", ".txt"] if cache.lookup(PAGE).type == "web" else [".pdf"])
