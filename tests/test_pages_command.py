"""``mind2web2 pages``: what the commands print, change, and return."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from functools import partial

import pytest

from judging import pdf_bytes, png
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
    cache.put_web(A, "The content of page a. " * 100, png(1100, 3000))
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
def data(command):
    """Runs a command with ``--json``, and returns what it printed."""
    return lambda action, *arguments: json.loads(command(action, *arguments, "--json")[1])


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
    assert f"  {ids[A]}  ready     {A}\n" in command("list", "--all")[1]
    [refused, _] = data("list")
    assert (refused["status"], refused["needs_attention"], refused["type"], refused["files"], refused["cited_by"]) == (
        "refused", True, None, [], [1])


def test_show_tells_what_was_captured_and_what_cites_it(command, data, ids, cache, tmp_path):
    status, text = command("show", ids[A])
    [text_file, screenshot] = cache.files(cache.entry(A))
    assert status == 0
    assert f"Cited in answer_1.md, line 2, under Clubs:\n  The first is {A} and the second [1]." in text
    assert "Text (2,299 characters, the first 1,500; --text prints all):\nThe content of page a. " in text
    assert text_file.name in text and screenshot.name in text
    assert len(command("show", A, "--text")[1]) > 2299

    page = data("show", A, "--images", str(tmp_path / "pictures"))
    assert [path.rsplit("/", 1)[1] for path in page["pictures"]] == [f"{ids[A]}-01.jpg", f"{ids[A]}-02.jpg"]
    assert (tmp_path / "pictures" / f"{ids[A]}-02.jpg").read_bytes().startswith(b"\xff\xd8")
    assert page["passages"] == [{"answer": 1, "line": 2, "above": ["Clubs"], "text": f"The first is {A} and the second [1]."}]
    assert page["text"].startswith("The content of page a. ") and (len(page["text"]), page["text_length"]) == (1500, 2299)
    assert len(data("show", A, "--text")["text"]) == 2299
    assert data("show", B)["text"] is None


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
        return Capture(text="The content", screenshot=[png()], final_url=url)


def test_capture_tries_the_pages_that_need_attention_again(command, data, ids, cache, monkeypatch):
    monkeypatch.setattr(pages_command, "BatchBrowserManager", StubBrowser)
    status, text = command("capture")
    assert status == 1  # since one is left
    assert f"ready     {ids[C]}  {C}\n" in text and f"refused   {ids[B]}  {B}  (The site refused" in text
    assert "1 of 2 pages still needs attention. To capture them where a person can help: add --window" in text
    assert cache.entry(C).stored and cache.entry(B).attempts == 2
    assert command("capture", C) == (0, f"ready     {ids[C]}  {C}\nCaptured 1 page; none needs attention any more.\n")
    command("accept", B)
    assert command("capture") == (0, "No page needs attention.\n") and data("capture") == []


@pytest.fixture
def window(tmp_path, monkeypatch, chromium):
    """Lets ``capture --window`` use a window that nobody sees."""
    monkeypatch.setenv(capture_window.PROFILE_VARIABLE, str(tmp_path / "profile"))
    monkeypatch.setattr(pages_command, "CaptureWindow",
                        partial(CaptureWindow, headless=True, channels=("chromium",)))
    for name in ("TEXT_SECONDS", "IMAGE_SECONDS"):  # what the local pages show, they show at once
        monkeypatch.setattr(page_info_retrieval, name, 0.5)


def test_capture_in_a_window_reports_what_waited_for_a_person(command, data, tmp_path, window):
    with LocalSite({"/open": Route(body=b"<h1>The content</h1>"),
                    "/closed": Route(403, b"<title>Are you a robot?</title>Verify that you are a person")}) as site:
        (tmp_path / "answers" / "agent" / "task" / "answer_1.md").write_text(f"{site.url('/open')} {site.url('/closed')}")
        opened, closed = (data("show", site.url(path))["id"] for path in ("/open", "/closed"))
        status, text = command("capture", opened, closed, "--window", "--wait", "1")
        assert status == 1
        assert f"stored    {opened}  " in text and f"waiting   {closed}  " in text and f"failed    {closed}  " in text
        assert "1 of 2 pages still needs attention. 1 page waited 1 seconds for a person in vain" in text
        assert [data("show", page)["status"] for page in (opened, closed)] == ["ready", "refused"]


def test_capture_in_a_window_reports_what_failed_or_led_to_another_page(command, data, tmp_path, window):
    with LocalSite({"/gone": Route(500), "/moved": Route(302, headers={"Location": "/page"}),
                    "/page": Route(body=b"<h1>The content</h1>")}) as site:
        gone, moved, page = map(site.url, ("/gone", "/moved", "/page"))
        (tmp_path / "answers" / "agent" / "task" / "answer_1.md").write_text(f"{gone} {moved} {page}")
        status, text = command("capture", gone, "--window")
        assert status == 1 and text.endswith("1 of 1 page still needs attention.\n")  # nobody could have helped
        assert [found["url"] for found in data("capture", moved, page, "--window")] == [moved, page]
        CacheFileSys(tmp_path / "cache" / "agent" / "task").remove(page)
        assert [found["url"] for found in data("capture", moved, "--window")] == [moved]
        assert data("show", page)["url"] == moved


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
