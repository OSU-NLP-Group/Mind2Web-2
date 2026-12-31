"""``mind2web2 pages``: what the commands print, change, and return."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from functools import partial

import pytest
from PIL import Image

from judging import CONTENT, pdf_bytes, png
from local_site import LocalSite, Route
from mind2web2 import capture_window
from mind2web2.capture_window import CaptureWindow
from mind2web2.cli import main
from mind2web2.cli import pages as pages_command
from mind2web2.utils import page_info_retrieval
from mind2web2.utils.cache_filesys import CacheFileSys
from mind2web2.utils.page_info_retrieval import Capture

A, B, C = "https://a.example.com/", "https://b.example.com/page", "https://c.example.com/page"


@pytest.fixture
def cache(tmp_path, monkeypatch) -> CacheFileSys:
    """The cache of a task with a page that is ready (A), one that the site refused (B), and one never captured (C)."""
    monkeypatch.chdir(tmp_path)
    answer = tmp_path / "answers" / "agent" / "task" / "answer_1.md"
    answer.parent.mkdir(parents=True)
    answer.write_text(f"# Clubs\nThe first is {A} and the second [1].\n\n[1]: {B}\n[2]: {C}")
    cache = CacheFileSys(tmp_path / "cache" / "agent" / "task")
    cache.put_web(A, "# The first club\n" + "The content of page a. " * 100, png(1100, 3000))
    cache.record_failure(B, "blocked: HTTP 403", blocked=True)
    return cache


@pytest.fixture
def command(cache, capsys):
    """Runs a command of ``mind2web2 pages`` for the agent, and returns its exit status and what it printed."""
    def run(action: str, *arguments: str) -> tuple[int, str]:
        status = main(["pages", action, "agent", *arguments])
        captured = capsys.readouterr()
        return status, captured.out + captured.err
    return run


@pytest.fixture
def data(cache, capsys):
    """Runs a command with ``--json``, and returns what it printed."""
    def run(action: str, *arguments: str):
        main(["pages", action, "agent", *arguments, "--json"])
        return json.loads(capsys.readouterr().out)
    return run


@pytest.fixture
def ids(data) -> dict[str, str]:
    return {page["url"]: page["id"] for page in data("list", "--all")}


def test_list_shows_the_pages_that_need_attention(command, data, ids):
    status, text = command("list")
    assert status == 0
    assert text == f"""\
agent: 3 pages in 1 task, 2 of them need attention

task
  {ids[B]}  refused   {B}
                      The site refused the browser: HTTP 403
  {ids[C]}  pending   {C}
                      Not captured yet

To capture them again: mind2web2 pages capture agent
"""
    assert f"  {ids[A]}  ready     {A}\n                      “The first club”\n" in command("list", "--all")[1]
    [refused, _] = data("list")
    assert (refused["status"], refused["needs_attention"], refused["type"], refused["files"], refused["cited_by"]) == (
        "refused", True, None, [], [1])


def test_show_tells_what_was_captured_and_what_cites_it(command, data, ids, cache, tmp_path):
    status, text = command("show", ids[A])
    [text_file, screenshot] = cache.files(cache.entry(A))
    assert status == 0
    assert f"Cited in answer_1.md, line 2, under Clubs:\n  The first is {A} and the second [1]." in text
    assert "Text (2,316 characters, the first 1,500; --text prints all):\n# The first club\nThe content of page a. " in text
    assert text_file.name in text and screenshot.name in text
    assert len(command("show", A, "--text")[1]) > 2316

    page = data("show", A, "--images", str(tmp_path / "pictures"))
    assert [path.rsplit("/", 1)[1] for path in page["pictures"]] == [f"{ids[A]}-01.jpg", f"{ids[A]}-02.jpg"]
    assert (tmp_path / "pictures" / f"{ids[A]}-02.jpg").read_bytes().startswith(b"\xff\xd8")
    assert page["passages"] == [{"answer": 1, "line": 2, "above": ["Clubs"], "text": f"The first is {A} and the second [1]."}]
    assert page["text"].startswith("# The first club\n") and (len(page["text"]), page["text_length"]) == (1500, 2316)
    assert len(data("show", A, "--text")["text"]) == 2316
    assert (page["heading"], data("show", B)["heading"], data("show", B)["text"]) == ("The first club", None, None)


def test_a_suggested_command_names_the_folders_that_are_not_the_usual_ones(cache, capsys, tmp_path):
    (tmp_path / "cache").rename(tmp_path / "my pages")
    assert main(["pages", "list", "agent", "--cache-dir", "my pages"]) == 0
    assert capsys.readouterr().out.endswith("To capture them again: mind2web2 pages capture agent --cache-dir 'my pages'\n")


def test_the_listed_pages_can_be_looked_over_in_small_pictures(command, data, cache, tmp_path):
    cache.put_pdf(C, pdf_bytes("Findings of the paper"))
    cache.record_failure("https://d.example.com/", "HTTP 503")
    for number in range(14):
        cache.put_web(f"https://e.example.com/{number}", CONTENT, png(1100, 1500, (0, 0, 10 * number)))
    cache.set_reviews({"https://e.example.com/13": "flagged"})
    status, text = command("list", "--all", "--images", str(tmp_path / "sheets"))
    first, second = (tmp_path / "sheets" / f"sheet-{number}.jpg" for number in (1, 2))
    assert status == 0 and text.endswith(f"\nPictures: {first}\n          {second}\n\nTo capture them again: "
                                         "mind2web2 pages capture agent\n")
    listed = {page["url"]: page for page in data("list", "--all", "--images", str(tmp_path / "sheets"))}
    assert [listed[url]["sheet"] for url in (A, B, C, "https://e.example.com/0", "https://e.example.com/12",
                                             "https://e.example.com/13")] == [
        str(first), None, str(first), str(first), str(first), str(second)]
    assert (listed[C]["heading"], listed["https://e.example.com/0"]["heading"]) == (
        "Findings of the paper", " ".join(CONTENT.split())[:100])
    with Image.open(first) as whole, Image.open(second) as part:
        assert whole.size == (1552, 1236) and part.size == (1552, 420)
        assert whole.getpixel((160, 200))[0] > 200  # the picture of page A, which is red
    assert "sheet" not in data("list")[0]


def test_a_page_that_cannot_be_read_is_listed_with_the_others(command, ids, cache, tmp_path):
    cache.put_pdf(B, pdf_bytes("A paper")[:300])
    cache.put_web(C, CONTENT, png())
    cache.set_reviews({B: "flagged", C: "flagged"})
    for file in cache.files(cache.entry(C)):
        file.unlink()
    status, text = command("list", "--all", "--images", str(tmp_path))
    assert status == 0 and "“The first club”" in text and text.count("Marked to be captured again") == 2


class StubBrowser:
    """Stands in for ``BatchBrowserManager``: page C can be captured now, and page B is refused again."""

    def __init__(self, **options):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exception):
        pass

    async def capture(self, url, logger):
        if url == B:
            return Capture(error="blocked: HTTP 403", blocked=True)
        return Capture(text=f"# The club\n{CONTENT}", screenshot=[png()], final_url=url)


def test_capture_tries_the_pages_that_need_attention_again(command, data, ids, cache, monkeypatch):
    monkeypatch.setattr(pages_command, "BatchBrowserManager", StubBrowser)
    status, text = command("capture")
    assert status == 1  # since one is left
    assert f"ready     {ids[C]}  {C}  (“The club”)\n" in text and f"refused   {ids[B]}  {B}  (The site refused" in text
    assert text.endswith("Captured 1 of 2 pages; 1 still needs attention. To capture them where a person can help: "
                         "add --window\n")
    assert cache.entry(C).stored and cache.entry(B).attempts == 2
    assert command("capture", C) == (
        0, f"ready     {ids[C]}  {C}  (“The club”)\nCaptured 1 page; none needs attention any more.\n")
    command("accept", B)
    assert command("capture") == (0, "No page needs attention.\n") and data("capture") == []


def test_capture_says_what_could_not_be_captured_again(command, data, ids, cache, monkeypatch):
    monkeypatch.setattr(pages_command, "BatchBrowserManager", StubBrowser)
    cache.put_web(B, CONTENT, png())  # which the site now refuses
    status, text = command("capture", B, C)
    assert status == 1
    assert f"failed    {ids[B]}  {B}  (blocked: HTTP 403; what was captured before is kept)\n" in text
    assert "Captured 1 of 2 pages; 1 stays as it was." in text
    cache.set_reviews({B: "flagged"})
    assert "Captured 1 of 2 pages; 1 still needs attention." in command("capture", B, C)[1]
    assert [(page["id"], page["captured"]) for page in data("capture", B, C)] == [(ids[B], False), (ids[C], True)]


@pytest.fixture
def window(tmp_path, monkeypatch, chromium):
    """Lets ``capture --window`` use a window that nobody sees."""
    monkeypatch.setenv(capture_window.PROFILE_VARIABLE, str(tmp_path / "profile"))
    monkeypatch.setattr(pages_command, "CaptureWindow",
                        partial(CaptureWindow, headless=True, channels=("chromium",)))
    for name in ("TEXT_SECONDS", "IMAGE_SECONDS"):  # what the local pages show, they show at once
        monkeypatch.setattr(page_info_retrieval, name, 0.5)


def test_capture_in_a_window_reports_what_waited_for_a_person(command, data, tmp_path, window):
    with LocalSite({"/open": Route(body=f"<h1>The club</h1>{CONTENT}".encode()),
                    "/closed": Route(403, b"<title>Are you a robot?</title>Verify that you are a person")}) as site:
        (tmp_path / "answers" / "agent" / "task" / "answer_1.md").write_text(f"{site.url('/open')} {site.url('/closed')}")
        opened, closed = (data("show", site.url(path))["id"] for path in ("/open", "/closed"))
        status, text = command("capture", opened, closed, "--window", "--wait", "1")
        assert status == 1
        assert f"stored    {opened}  {site.url('/open')}  (“The club”)\n" in text
        assert f"waiting   {closed}  " in text and f"failed    {closed}  " in text
        assert "Captured 1 of 2 pages; 1 still needs attention. 1 page waited 1 seconds for a person in vain" in text
        assert [data("show", page)["status"] for page in (opened, closed)] == ["ready", "refused"]


def test_capture_in_a_window_reports_what_failed_or_led_to_another_page(command, data, tmp_path, window):
    with LocalSite({"/gone": Route(500), "/moved": Route(302, headers={"Location": "/page"}),
                    "/page": Route(body=CONTENT.encode())}) as site:
        gone, moved, page = map(site.url, ("/gone", "/moved", "/page"))
        (tmp_path / "answers" / "agent" / "task" / "answer_1.md").write_text(f"{gone} {moved} {page}")
        status, text = command("capture", gone, "--window")
        assert status == 1 and text.endswith("; 1 still needs attention.\n")  # with which nobody could have helped
        assert [found["url"] for found in data("capture", moved, page, "--window")] == [moved, page]
        CacheFileSys(tmp_path / "cache" / "agent" / "task").remove(page)
        assert data("show", page)["url"] == moved
        # Nothing seems wrong with this one, so that a person tells what to capture
        status, text = command("capture", page, "--window", "--wait", "1")
        assert status == 1 and f"{moved}  (nobody told what to capture)\nCaptured 0 of 1 page; 1 stays as it was." in text
        assert data("show", moved)["status"] == "ready"


def test_decisions_about_pages(command, data, ids):
    assert command("accept", ids[B], C) == (0, f"accepted  {ids[B]}  {B}\naccepted  {ids[C]}  {C}\n")
    assert command("flag", ids[A])[1] == f"flagged   {ids[A]}  {A}\n"
    assert [page["url"] for page in data("list")] == [A]
    assert command("clear", ids[A], ids[B])[1] == f"ready     {ids[A]}  {A}\nrefused   {ids[B]}  {B}\n"


def test_a_page_that_is_not_known_changes_nothing(command, data, ids):
    status, text = command("accept", ids[B], "deadbeef")
    assert (status, text) == (1, "No page of 'agent' has the ID or the URL 'deadbeef'\n")
    assert [page["url"] for page in data("list")] == [B, C]
    assert command("list", "--task", "other")[0] == 1


def test_a_page_that_is_listed_as_another_one_can_be_changed(command, data, ids, cache, tmp_path):
    cache.put_web(B, "The content", png(), final_url=C)  # so that page B is listed for C, too
    assert data("show", C)["id"] == data("show", ids[C])["id"] == ids[B]
    status, text = command("accept", ids[C])
    assert status == 0 and f"The capture of {B} led to {ids[C]}, and is used for both.\n" in text
    status, text = command("remove", C)
    assert status == 0 and f"nothing was stored  {ids[C]}  {C}\n" in text
    assert f"The capture of {B} led to that page, and is used for both. To delete it: " in text
    assert cache.entry(B).stored
    (tmp_path / "c.pdf").write_bytes(pdf_bytes("Page c"))
    assert command("store", C, str(tmp_path / "c.pdf")) == (0, f"accepted  {ids[C]}  {C}\n")
    assert (cache.entry(B).type, cache.entry(C).type) == ("web", "pdf")


def test_files_from_another_browser_can_be_stored(command, data, ids, tmp_path, chromium):
    paper, picture, text, page, other = (tmp_path / name for name in ("a.pdf", "a.png", "a.md", "a.mhtml", "a.zip"))
    paper.write_bytes(pdf_bytes("A paper"))
    picture.write_bytes(png())
    text.write_text("# What the page says")
    page.write_bytes(b"MIME-Version: 1.0\r\nContent-Type: multipart/related; type=\"text/html\"; boundary=\"b\"\r\n\r\n--b\r\n"
                     b"Content-Type: text/html\r\nContent-Location: https://b.example.com/page\r\n\r\n"
                     b"<h1>What the saved page says</h1>\r\n--b--\r\n")
    other.write_bytes(b"PK")
    assert command("store", ids[B], str(paper))[1] == f"accepted  {ids[B]}  {B}\n"
    assert data("show", B)["type"] == "pdf"
    command("store", ids[B], str(text), str(picture))
    assert (data("show", B)["type"], data("show", B)["text"]) == ("web", "# What the page says")
    command("store", ids[C], str(page))
    assert data("show", C)["text"].strip() == "# What the saved page says"
    for wrong in ([other], [text], [paper, text]):
        status, _ = command("store", ids[B], *map(str, wrong))
        assert status == 1
    assert data("show", B)["text"] == "# What the page says"
    command("store", ids[B], str(picture))  # a page of which there is only a picture
    assert (data("show", B)["type"], data("show", B)["text"]) == ("web", "")


def test_what_belongs_to_a_saved_page_is_found_next_to_it(command, ids, cache, tmp_path, chromium):
    page, folder = tmp_path / "Prices.html", tmp_path / "Prices_files"
    page.write_text('<h1>Prices</h1><img src="./Prices_files/a.png">')
    warning = "The pictures and styles of the page are not in the file."
    assert warning in command("store", ids[B], str(page))[1]
    without = Image.open(io.BytesIO(cache.screenshot(cache.entry(B)))).height
    folder.mkdir()
    (folder / "a.png").write_bytes(png(600, 900))
    for files in ([page], [page, folder]):
        status, text = command("store", ids[B], *map(str, files))
        assert (status, text) == (0, f"accepted  {ids[B]}  {B}\n")
        assert Image.open(io.BytesIO(cache.screenshot(cache.entry(B)))).height > without + 100


def test_pages_are_added_and_removed(command, data):
    assert command("add", "example.com/new")[0] == 1  # to which task?
    assert data("add", "example.com/new", "--task", "task")[0]["status"] == "pending"
    assert [page["url"] for page in data("list", "--all")] == [A, B, C, "https://example.com/new"]
    assert command("remove", "https://example.com/new")[0] == 0
    assert [page["url"] for page in data("list", "--all")] == [A, B, C]


def test_output_to_a_pipe_can_have_any_character(cache, tmp_path):
    cache.put_web(A, "价格 10 €", png())
    cache.put_web(B, "half a character: \udc80", png())
    for page, text in {A: "价格 10 €", B: "half a character: ?"}.items():
        printed = subprocess.run([sys.executable, "-c", "from mind2web2.cli import main; raise SystemExit(main())",
                                  "pages", "show", "agent", page], capture_output=True, check=True,
                                 env={**os.environ, "PYTHONIOENCODING": "cp1252"}).stdout  # as on Windows
        assert printed.decode("utf-8").endswith(f"{text}\n")


def test_an_unknown_agent_is_an_error_that_names_the_known_ones(cache, capsys):
    assert main(["pages", "list", "nobody"]) == 1
    assert capsys.readouterr().err == "No agent 'nobody' under answers or cache. Agents: agent\n"
