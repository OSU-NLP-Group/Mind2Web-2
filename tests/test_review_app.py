"""The app of ``mind2web2 review``: what its server answers, and what a person sees and does in the browser."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import logging
import re
import shlex
import signal
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from contextlib import asynccontextmanager

import pytest
import uvicorn
from fastapi.testclient import TestClient
from patchright.async_api import async_playwright, expect
from PIL import Image

from judging import CONTENT, pdf_bytes, png
from local_site import LocalSite, Route
from mind2web2 import capture_window
from mind2web2.cli import main
from mind2web2.review import AgentPages
from mind2web2.review_app import server
from mind2web2.review_app.server import create_app
from mind2web2.utils import page_info_retrieval
from mind2web2.utils.cache_filesys import CacheFileSys

expect.set_options(timeout=15_000)  # since a machine that runs many tests at once takes long to open a window

A, B, C, D = (f"https://{letter}.example.com/page" for letter in "abcd")
ANSWER = f"""# Clubs
- The **first** club opened in 1981. [1]
- The second one is [a cellar]({B}), and the third [a bar]({C}) with a menu [4].

[1]: {A}
[4]: {D}
"""
CHECK = "Verify you are not a robot"
CAPTURE, OPEN = "button:text('Capture this tab')", "button:text('Open the cited page')"  # in the panel of a waiting tab
CELLAR = Route(body=b"<h1>The cellar</h1>" + b"<p>The second club is a cellar.</p>" * 200)


def guarded(handler) -> Route:
    """The cellar's page, which shows a check until its button is pressed."""
    if "passed=1" in (handler.headers.get("Cookie") or ""):
        return CELLAR
    return Route(403, b"<title>Are you a robot?</title><button onclick=\"document.cookie = 'passed=1; path=/'; "
                      b"location.reload()\">I am a person</button>")


@pytest.fixture
def write_answer(tmp_path):
    def write(text: str, agent: str = "agent") -> None:
        answer = tmp_path / "answers" / agent / "clubs" / "answer_1.md"
        answer.parent.mkdir(parents=True, exist_ok=True)
        answer.write_text(text)
    return write


@pytest.fixture
def cache(tmp_path, write_answer) -> CacheFileSys:
    """The cache of a task: A is ready, B was refused, C shows a check, and D is a PDF."""
    write_answer(ANSWER)
    cache = CacheFileSys(tmp_path / "cache" / "agent" / "clubs")
    cache.put_web(A, "The first club opened in 1981. " * 120, png(1100, 12000, (240, 240, 240)))
    cache.record_failure(B, "blocked: HTTP 403", blocked=True)
    cache.put_web(C, CHECK, png(1100, 800))
    cache.put_pdf(D, pdf_bytes("The menu", "Drinks"))
    return cache


@pytest.fixture
def app(tmp_path, cache, monkeypatch):
    monkeypatch.setenv(capture_window.PROFILE_VARIABLE, str(tmp_path / "profile"))
    for name in ("TEXT_SECONDS", "IMAGE_SECONDS"):  # what the local pages show, they show at once
        monkeypatch.setattr(page_info_retrieval, name, 0.5)
    return create_app(tmp_path / "cache", tmp_path / "answers", "agent", headless=True, channels=("chromium",))


# ------------------------------------------------------------------ the server


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app, base_url="http://127.0.0.1:8642")


@pytest.fixture
def told(app):
    """What a page of the app is told first: its tasks."""
    def tasks() -> list[dict]:
        async def first() -> list[dict]:
            events = app.state.desk.events("agent")
            await anext(events)
            message = await anext(events)
            assert (await anext(events)).startswith("event: jobs")  # also if there are none, for a page from before
            await events.aclose()
            return json.loads(message.partition("data: ")[2])["changed"]
        return asyncio.run(first())
    return tasks


@pytest.fixture
def ids(told) -> dict[str, str]:
    return {page["url"]: page["id"] for page in told()[0]["pages"]}


def post(client: TestClient, action: str, **body) -> tuple[int, str]:
    response = client.post(f"/api/{action}", json={"agent": "agent", **body})
    return response.status_code, response.json()["detail"] if response.status_code >= 400 else ""


def test_an_open_page_is_told_what_the_pages_are(told, client):
    [task] = told()
    assert (task["id"], task["runs"]) == ("clubs", [1])
    assert [(page["url"], page["status"], page["attention"], page["type"]) for page in task["pages"]] == [
        (A, "ready", False, "web"), (B, "refused", True, "failed"), (C, "check", True, "web"), (D, "ready", False, "pdf")]
    assert task["pages"][1]["cited_for"] == "The second one is a cellar, and the third a bar with a menu [4]."
    assert client.get("/api/agents").json() == {"agents": ["agent"], "start": "agent"}
    assert client.get("/api/events?agent=nobody").status_code == 404


def test_a_decision_does_not_wait_until_every_task_has_been_read(app, tmp_path, monkeypatch):
    """An open page of the app that is looked at again asks for all of them."""
    for number in range(20):
        answer = tmp_path / "answers" / "agent" / f"task{number:02}" / "answer_1.md"
        answer.parent.mkdir()
        answer.write_text(f"https://example.com/{number}")
    read = server._task

    def slowly(pages, task_id):
        time.sleep(0.05)
        return read(pages, task_id)

    monkeypatch.setattr(server, "_task", slowly)
    desk = app.state.desk

    async def main() -> None:
        async def all_tasks() -> float:
            events, start = desk.events("agent"), time.monotonic()
            for _ in range(3):
                await anext(events)
            await events.aclose()
            return time.monotonic() - start

        first = asyncio.create_task(all_tasks())
        await asyncio.sleep(0.1)
        start = time.monotonic()
        await desk.ask("agent", lambda pages: None)
        assert time.monotonic() - start < 0.5 < await first
        assert await all_tasks() < 0.5  # since nothing has changed
    asyncio.run(main())


def test_the_answers_tell_where_they_cite_each_page(client, ids):
    answers = client.get("/api/answers?agent=agent&task=clubs").json()
    assert answers["passages"][ids[A]] == [{"run": 1, "line": 2, "above": ["Clubs"]}]
    assert [line["number"] for line in answers["answers"]["1"]] == [1, 2, 3, 5, 6]
    assert answers["answers"]["1"][1]["pieces"] == [
        ["The ", False, []], ["first", True, []], [" club opened in 1981. ", False, []], ["[1]", False, [ids[A]]]]


def test_the_files_of_a_page_are_sent_as_the_judge_sees_them(client, cache):
    def get(url: str, what: str):
        response = client.get(f"/files/agent/clubs/{cache.entry(url).file}/{what}")
        assert response.status_code == 200 and "immutable" in response.headers["cache-control"]
        return response

    thumbnail = Image.open(io.BytesIO(get(A, "thumbnail").content))
    assert thumbnail.size == (480, 600)
    assert Image.open(io.BytesIO(get(D, "thumbnail").content)).size == (480, 600)
    assert Image.open(io.BytesIO(get(C, "thumbnail").content)).size == (480, 349)
    assert get(A, "screenshot").content == cache.screenshot(cache.entry(A))
    assert get(C, "text").json() == {"text": CHECK, "read": len(CHECK)}
    assert get(D, "text").json()["text"].split() == ["The", "menu", "Drinks"]
    assert get(D, "sizes").json() == [[600, 800], [600, 800]]
    assert Image.open(io.BytesIO(get(D, "pages/1").content)).width == 1100


def test_files_that_are_not_named_by_their_content_are_not_kept_by_the_browser(tmp_path, client):
    """Those of an earlier version, which two caches can have under one name with different contents."""
    name = hashlib.md5(A.encode()).hexdigest()
    folder = tmp_path / "cache" / "agent" / "clubs"
    (folder / f"{name}.txt").write_text("The first club")
    (folder / f"{name}.jpg").write_bytes(png())
    (folder / "index.json").write_text(json.dumps({A: "web"}))
    for what in ("text", "thumbnail", "screenshot"):
        assert client.get(f"/files/agent/clubs/{name}/{what}").headers["cache-control"] == "no-cache"


@pytest.mark.parametrize("url, what, method", [(A, "screenshot", "screenshot"), (A, "thumbnail", "screenshot"),
                                               (C, "text", "text"), (D, "sizes", "pdf"), (D, "pages/0", "pdf")])
def test_a_file_is_gone_once_its_page_has_been_stored_anew(client, cache, monkeypatch, url, what, method):
    """Also for a request that was under way then: the app has asked for the picture that it showed until then."""
    read, file = getattr(CacheFileSys, method), cache.entry(url).file

    def read_what_was_stored_anew(self, entry):
        cache.put_web(url, "Another capture", png())
        return read(self, entry)

    monkeypatch.setattr(CacheFileSys, method, read_what_was_stored_anew)
    assert client.get(f"/files/agent/clubs/{file}/{what}").status_code == 404


def test_the_browser_asks_whether_the_files_of_the_app_have_changed(client):
    for path in ("/", "/js/main.js", "/app.css"):
        response = client.get(path)
        assert response.headers["cache-control"] == "no-cache"
        assert client.get(path, headers={"If-None-Match": response.headers["etag"]}).status_code == 304


def test_no_other_file_is_sent(client, cache):
    file = cache.entry(A).file
    for path in ("clubs/index/text", f"clubs/{file}/sizes", f"other/{file}/text", f"clubs/{cache.entry(D).file}/pages/2",
                 "clubs/..%2F..%2Findex/text"):
        assert client.get(f"/files/agent/{path}").status_code == 404, path
    assert client.get("/api/answers?agent=agent&task=../clubs").status_code == 404


def test_the_text_ends_where_that_of_the_judge_does(app, client, cache):
    limit = app.state.desk.config.max_text_bytes
    cache.put_web(A, "é" * limit, png())
    text = client.get(f"/files/agent/clubs/{cache.entry(A).file}/text").json()
    assert (len(text["text"]), text["read"]) == (limit, limit // 2)


def test_decisions_are_kept_in_the_cache(client, cache, ids, told):
    assert post(client, "accept", ids=[ids[B], ids[C]]) == (204, "")
    assert post(client, "flag", ids=[ids[A]]) == (204, "")
    assert [page["status"] for page in told()[0]["pages"]] == ["flagged", "accepted", "accepted", "ready"]
    post(client, "clear", ids=list(ids.values()))
    assert {entry.review for entry in cache.entries()} == {""}
    assert post(client, "accept", ids=[ids[A], "deadbeef"]) == (404, "No page of 'agent' has the ID 'deadbeef'")
    assert cache.entry(A).review == ""


def test_a_page_can_be_added(client, told):
    page_id = client.post("/api/add", json={"agent": "agent", "task": "clubs", "url": "e.example.com/new"}).json()["id"]
    page = told()[0]["pages"][-1]
    assert (page["id"], page["url"], page["status"]) == (page_id, "https://e.example.com/new", "pending")
    assert post(client, "add", task="clubs", url="javascript:alert(1)")[0] == 422
    assert post(client, "add", task="../other", url=A) == (404, "There is no task '../other'")


def test_files_from_another_browser_can_be_stored(client, cache, ids):
    def store(*files):
        return client.post(f"/api/store?agent=agent&id={ids[B]}", files=[("files", file) for file in files])

    assert store(("saved.pdf", pdf_bytes("The cellar"))).json() == {"hint": ""}
    assert (cache.entry(B).type, cache.entry(B).review) == ("pdf", "ok")
    assert store(("1.png", png(1100, 700)), ("2.png", png(1100, 500))).status_code == 200
    with Image.open(io.BytesIO(cache.screenshot(cache.entry(B)))) as image:
        assert image.size == (1100, 1200)
    refused = store(("archive.zip", b"PK"))
    assert (refused.status_code, refused.json()["detail"]) == (
        422, "archive.zip is neither a PDF nor a page saved as MHTML or HTML")


def test_a_page_is_stored_with_the_folder_that_was_saved_with_it(client, cache, ids, chromium):
    def store(*names: str) -> tuple[int, str]:
        """The height of the page with these files, and the hint."""
        contents = {"page.html": b'<h1>The cellar</h1><img src="page_files/cellar.png">', "page_files/cellar.png": png(600, 900)}
        response = client.post(f"/api/store?agent=agent&id={ids[B]}", files=[("files", (name, contents[name])) for name in names])
        return Image.open(io.BytesIO(cache.screenshot(cache.entry(B)))).height, response.json()["hint"]

    without, hint = store("page.html")
    assert hint.startswith("The pictures and styles of the page are not in the file.")
    height, hint = store("page_files/cellar.png", "page.html")
    assert height > without + 100 and hint == ""


def test_a_file_is_stored_for_the_very_page_that_was_named(client, cache, ids):
    cache.remove(B)
    cache.put_web(A, "The cellar", png(), final_url=B)  # so that page A is listed for B, too
    client.post(f"/api/store?agent=agent&id={ids[B]}", files=[("files", ("b.pdf", pdf_bytes("The cellar")))])
    assert (cache.entry(A).type, cache.entry(B).type) == ("web", "pdf")


def until(condition) -> None:
    end = time.monotonic() + 20
    while not condition():
        assert time.monotonic() < end
        time.sleep(0.05)


@pytest.mark.parametrize("decision", ["store", "accept"])
def test_a_capture_under_way_does_not_replace_what_a_person_stores_or_keeps(
        app, client, cache, write_answer, told, chromium, decision):
    with LocalSite({"/cellar": Route(respond=guarded)}) as site, client:
        write_answer(url := site.url("/cellar"))
        cache.record_failure(url, "blocked: HTTP 403", blocked=True)
        page_id = told()[0]["pages"][0]["id"]
        assert post(client, "capture", ids=[page_id]) == (204, "")
        [job] = app.state.desk.window.jobs
        until(lambda: job.state == "waiting")
        if decision == "accept":
            post(client, "accept", ids=[page_id])
        else:
            client.post(f"/api/store?agent=agent&id={page_id}", files=[("files", ("saved.pdf", pdf_bytes("The cellar")))])
        assert (job.state, cache.entry(url).type, cache.entry(url).review) == (
            "skipped", "failed" if decision == "accept" else "pdf", "ok")


def test_the_same_page_can_be_captured_for_two_agents(app, client, write_answer, chromium):
    with LocalSite({"/cellar": Route(respond=guarded)}) as site, client:
        for agent in ("agent", "other"):
            write_answer(site.url("/cellar"), agent)
            pages = client.get(f"/api/answers?agent={agent}&task=clubs").json()["passages"]
            for _ in range(2):  # the second request finds the capture under way
                assert client.post("/api/capture", json={"agent": agent, "ids": [*pages][:1]}).status_code == 204
        assert [job.owner[0] for job in app.state.desk.window.jobs] == ["agent", "other"]


def test_a_cache_that_cannot_be_read_does_not_hide_the_others(tmp_path, client, told, ids):
    broken = tmp_path / "cache" / "agent" / "broken" / "index.json"
    broken.parent.mkdir()
    broken.write_text("{")
    problem, clubs = told()
    assert str(broken) in problem["problem"] and problem["pages"] == []
    assert len(clubs["pages"]) == 4 and clubs["problem"] == ""
    assert post(client, "accept", ids=[ids[B]]) == (204, "")


@pytest.mark.parametrize("headers, status", [
    ({}, 204),
    ({"Origin": "http://127.0.0.1:8642"}, 204),
    ({"Origin": "https://evil.example.com"}, 403),
    ({"Origin": "null"}, 403),
    ({"Host": "evil.example.com", "Origin": "http://evil.example.com"}, 403),  # a domain that points to this computer
])
def test_requests_from_other_web_pages_are_refused(client, ids, headers, status):
    response = client.post("/api/accept", json={"agent": "agent", "ids": [ids[B]]}, headers=headers)
    assert response.status_code == status


def test_the_page_may_load_nothing_from_elsewhere_and_not_be_framed(client):
    policy = client.get("/").headers["content-security-policy"]
    assert "default-src 'self'" in policy and "frame-ancestors 'none'" in policy


def test_a_server_on_every_interface_answers_for_ip_addresses_but_no_other_names(tmp_path):
    app = create_app(tmp_path, tmp_path, allowed_hosts=("localhost", "*"))
    for host, status in {"192.168.1.20:8642": 200, "[fe80::1]:8642": 200, "evil.example.com": 403}.items():
        assert TestClient(app).get("/api/agents", headers={"Host": host}).status_code == status, host


def test_the_command_serves_the_app_until_it_is_interrupted(tmp_path, cache):
    command = [sys.executable, "-c", "from mind2web2.cli import main; raise SystemExit(main())", "review", "--no-browser",
               "--cache-dir", str(tmp_path / "cache"), "--answers-dir", str(tmp_path / "answers")]
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as process:
        try:
            address = process.stdout.readline().removeprefix("The app is at ").strip()
            assert process.stdout.readline() == "Press Ctrl+C to stop it.\n"
            with urllib.request.urlopen(f"{address}/api/agents", timeout=10) as response:
                assert json.load(response) == {"agents": ["agent"], "start": "agent"}
        finally:
            process.send_signal(signal.SIGINT)
        output, _ = process.communicate(timeout=20)
    assert (process.returncode, output) == (0, "")


def test_the_app_knows_the_command_that_starts_it_again(tmp_path, cache, monkeypatch):
    created = []
    monkeypatch.setattr(server, "create_app", lambda *arguments: created.append(arguments) or create_app(*arguments))
    monkeypatch.setattr(server._Server, "run", lambda self, sockets: None)
    folders = ("--cache-dir", str(tmp_path / "cache"), "--answers-dir", str(tmp_path / "answers"))
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        port = str(other.getsockname()[1])
    assert main(["review", "agent", "--no-browser", "--port", port, *folders]) == 0
    assert created[0][-1] == shlex.join(["uv", "run", "mind2web2", "review", "agent", *folders, "--port", port])


def test_the_command_says_why_it_cannot_listen(tmp_path, cache, capsys):
    folders = ("--cache-dir", str(tmp_path / "cache"), "--answers-dir", str(tmp_path / "answers"))
    assert main(["review", "--host", "192.0.2.1", *folders]) == 1  # an address that no computer has
    assert capsys.readouterr().err.startswith("The app cannot listen on 192.0.2.1: ")
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        assert main(["review", "--port", str(port), *folders]) == 1
    assert capsys.readouterr().err.startswith(f"The app cannot listen on 127.0.0.1, port {port}: ")
    with pytest.raises(SystemExit):
        main(["review", "--port", "99999", *folders])
    assert "must be at most 65535" in capsys.readouterr().err


@pytest.mark.parametrize("name, opens", [("default", True), ("w3m", False)])
def test_the_app_is_not_opened_in_a_browser_for_the_terminal(monkeypatch, name, opens):
    opened = []
    browser = webbrowser.GenericBrowser(f"/usr/bin/{name}")
    monkeypatch.setattr(browser, "open", opened.append)
    monkeypatch.setattr(webbrowser, "get", lambda: browser)
    server._open_browser("http://127.0.0.1:8642")
    assert bool(opened) == opens


def test_the_types_of_the_apps_files_do_not_depend_on_the_computer():
    """On Windows, programs can register others, and a browser runs no script that is sent as plain text."""
    script = ("import mimetypes; mimetypes.add_type('text/plain', '.js'); import mind2web2.review_app.server; "
              "print(mimetypes.guess_type('main.js')[0])")
    assert subprocess.run([sys.executable, "-c", script], capture_output=True, text=True).stdout == "text/javascript\n"


def test_the_command_says_which_agents_there_are(tmp_path, cache, capsys):
    folders = ("--cache-dir", str(tmp_path / "cache"), "--answers-dir", str(tmp_path / "answers"))
    assert main(["review", "nobody", *folders]) == 1
    assert "No agent 'nobody'" in (error := capsys.readouterr().err) and error.endswith("Agents: agent\n")
    assert main(["review", "--cache-dir", str(tmp_path / "x"), "--answers-dir", str(tmp_path / "y")]) == 1
    assert "No agent has answers in" in capsys.readouterr().err


# ------------------------------------------------------------------ the app in the browser


@pytest.fixture
def in_browser(app, chromium):
    """Runs ``steps(page, desk)`` with the app open at an address, and fails if the page reports an error.

    ``expected`` is a part of the errors that belong to the test.
    """
    def run(steps, address: str = "", expected: str = "") -> None:
        async def main() -> None:
            async with serving(app) as url, async_playwright() as playwright:
                browser = await playwright.chromium.launch(channel="chromium")
                page = await browser.new_page(viewport={"width": 1280, "height": 800}, reduced_motion="reduce")
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("console", lambda message: errors.append(message.text) if is_error(message) else None)
                await page.goto(f"{url}/{address}")
                await page.locator("main").first.wait_for(state="attached")  # until which there is nothing that a key could do
                async with asyncio.timeout(60):
                    await steps(page, app.state.desk)
                assert [error for error in errors if not expected or expected not in error] == []
                await browser.close()
        asyncio.run(main())
    return run


def is_error(message) -> bool:
    """Whether the page reports an error with a message of its console.

    It is none that a file of a stored page is gone: a picture that was on its
    way when the test stored the page anew.
    """
    gone = "/files/" in message.location["url"] and "status of 404" in message.text
    return message.type == "error" and not gone


@asynccontextmanager
async def serving(app, port: int = 0):
    server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="warning", timeout_graceful_shutdown=1))
    running = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        await app.state.desk.close()
        server.should_exit = True
        await running


async def until_async(condition) -> None:
    async with asyncio.timeout(20):
        while not condition():
            await asyncio.sleep(0.05)


async def decided(cache, *reviews: str, urls=None) -> None:
    """Wait until this is stored as the decisions about the pages; the app shows them before that."""
    await until_async(lambda: [cache.entry(url).review for url in urls or (A, B, C, D)] == [*reviews])


def page_id(url: str) -> str:
    return hashlib.sha256(f"clubs {url}".encode()).hexdigest()[:8]


def tile(page, url: str):
    return page.locator(".tile", has=page.locator(f".site:text-is('{url.split('/')[2]}')"))


def test_the_sheet_starts_with_what_needs_attention(in_browser):
    async def steps(page, desk):
        await expect(page.locator(".tile")).to_have_count(2)
        await expect(tile(page, B)).to_contain_text("The site refused the browser")
        await expect(tile(page, B)).to_contain_text("The second one is a cellar")
        await expect(tile(page, C)).to_contain_text("Shows a bot check")
        await page.click("text=All pages")
        await expect(page.locator(".tile")).to_have_count(4)
        await page.keyboard.press("/")
        await page.keyboard.type("d.example")
        await expect(page.locator(".tile")).to_have_count(1)
        for _ in range(2):  # to the page that was found, and into it
            await page.keyboard.press("Enter")
        await expect(page.locator(".about h1")).to_have_text("d.example.com/page")
        await page.keyboard.press("/")
        await page.keyboard.type("jazz")
        await expect(page.locator(".nothing")).to_contain_text("No page or task matches “jazz”")
    in_browser(steps)


def test_the_keyboard_goes_through_the_pages_and_every_decision_can_be_undone(in_browser, cache):
    async def steps(page, desk):
        await expect(page.locator(".tile")).to_have_count(2)
        for key in ("ArrowRight", "Enter"):
            await page.keyboard.press(key)
        await expect(page.locator(".about h1")).to_have_text("b.example.com/page")
        await expect(page.locator(".passage mark")).to_have_text("a cellar")
        await page.keyboard.press("a")  # which goes on to the next page
        await expect(page.locator(".about h1")).to_have_text("c.example.com/page")
        await decided(cache, "ok", urls=[B])
        await page.keyboard.press("Escape")
        await expect(tile(page, B).locator(".mark.accepted")).to_have_count(1)  # it stays listed for now
        await page.keyboard.press("z")
        await expect(tile(page, B).locator(".mark")).to_have_count(0)
        await decided(cache, "", urls=[B])
    in_browser(steps)


def test_undo_takes_back_the_last_decision_and_shows_its_page(in_browser, cache, monkeypatch):
    decide = AgentPages.decide

    def slowly(self, decisions):  # as for an agent with thousands of pages
        time.sleep(0.3)
        return decide(self, decisions)

    monkeypatch.setattr(AgentPages, "decide", slowly)

    async def steps(page, desk):
        opened = page.locator(".about h1")
        for key in ("ArrowRight", "Enter", "a", "a", "ArrowLeft"):  # keeps B and C, the last one, and goes back to B
            await page.keyboard.press(key)
        await expect(opened).to_have_text("b.example.com/page")
        await page.keyboard.press("z")
        await expect(opened).to_have_text("c.example.com/page")
        await asyncio.sleep(1.5)  # by then, the server has done all of it
        assert (cache.entry(B).review, cache.entry(C).review) == ("ok", "")
    in_browser(steps)


def test_the_second_click_of_a_double_click_does_nothing(in_browser, cache, ids):
    async def steps(page, desk):
        for action, status in {"Keep as it is": "ok", "Take back": "", "Flag as wrong": "flagged"}.items():
            await page.locator(f".head >> text={action}").click(click_count=2, delay=50)
            await asyncio.sleep(0.5)  # another action is at its place by now
            await decided(cache, status, urls=[C])
    in_browser(steps, f"#/agent/all/{ids[C]}")


def test_a_double_click_undoes_only_one_decision(in_browser, cache):
    async def steps(page, desk):
        for key in ("ArrowRight", "a", "ArrowRight", "a"):
            await page.keyboard.press(key)
        await expect(page.locator(".mark.accepted")).to_have_count(2)
        for remaining in (1, 0):  # after the first click, the other notice moves to its place, and after that a page is there
            await page.locator(".notice >> text=Undo").last.click(click_count=2, delay=50)
            await expect(page.locator(".mark.accepted")).to_have_count(remaining)
            await expect(page.locator(".notice")).to_have_count(remaining)
        assert await page.locator(".loupe").count() == 0
    in_browser(steps)


def test_an_old_decision_can_be_taken_back(in_browser, cache):
    cache.set_reviews({B: "ok", A: "flagged"})

    async def steps(page, desk):
        await expect(page.locator(".tile")).to_have_count(4)
        await page.keyboard.press("ControlOrMeta+a")
        await page.keyboard.press("u")
        await expect(page.locator(".notice")).to_contain_text("Took back the decision about 2 pages")
        await expect(page.locator(".mark")).to_have_count(0)
        await decided(cache, "", "", "", "")
    in_browser(steps, "#/agent/all")


def test_undo_does_not_reach_the_pages_of_another_agent(in_browser, tmp_path, cache, write_answer):
    write_answer(B, "other")
    other = CacheFileSys(tmp_path / "cache" / "other" / "clubs")
    other.record_failure(B, "blocked: HTTP 403", blocked=True)
    other.set_reviews({B: "ok"})

    async def steps(page, desk):
        for key in ("ArrowRight", "a"):
            await page.keyboard.press(key)
        await expect(tile(page, B).locator(".mark.accepted")).to_have_count(1)
        await page.select_option(".agent select", "other")
        await expect(page.locator(".filters [aria-selected=true]")).to_have_text("All pages 1")
        await page.keyboard.press("z")
        await asyncio.sleep(0.5)
        assert (cache.entry(B).review, other.entry(B).review) == ("ok", "ok")
    in_browser(steps)


def test_a_key_that_is_held_acts_once(in_browser, cache):
    async def steps(page, desk):
        async def hold(key: str) -> None:
            for _ in range(4):
                await page.keyboard.down(key)
            await page.keyboard.up(key)

        await expect(page.locator(".tile")).to_have_count(4)
        await hold("ArrowRight")  # goes on, up to the last page
        await expect(tile(page, D)).to_have_class("tile current ")
        await hold("ArrowLeft")
        await hold("Enter")
        await expect(page.locator(".about h1")).to_have_text("a.example.com/page")
        await hold("x")
        await expect(page.locator(".about h1")).to_have_text("b.example.com/page")
        await expect(page.locator(".notice")).to_have_count(1)
        await decided(cache, "flagged", "", "", "")
    in_browser(steps, "#/agent/all")


def test_the_slider_can_be_moved_with_the_keyboard(in_browser):
    async def steps(page, desk):
        await page.keyboard.press("ArrowRight")
        slider = page.locator("input[type=range]")
        await slider.focus()
        for key in ("ArrowRight", "ArrowRight", "End"):
            await page.keyboard.press(key)
        await expect(slider).to_have_value("360")
        await expect(slider).to_be_focused()
        await slider.click()  # after which the keys go through the pages again
        await expect(slider).not_to_be_focused()
        await page.keyboard.press("ArrowRight")
        await expect(tile(page, C)).to_be_focused()
    in_browser(steps)


def test_a_file_is_stored_for_the_page_on_which_it_is_dropped(in_browser, tmp_path, cache):
    saved = tmp_path / "saved.pdf"
    saved.write_bytes(pdf_bytes("The cellar"))

    async def steps(page, desk):
        cdp = await page.context.new_cdp_session(page)

        async def drag(event: str, x: float, y: float) -> None:
            await cdp.send("Input.dispatchDragEvent", {"type": event, "x": x, "y": y, "data": {
                "items": [], "files": [str(saved)], "dragOperationsMask": 1}})

        async def drop(x: float, y: float) -> None:
            for event in ("dragEnter", "dragOver", "drop"):
                await drag(event, x, y)

        box = await tile(page, B).bounding_box()
        await drag("dragEnter", box["x"] + 50, box["y"] + 50)
        await expect(tile(page, B)).to_contain_text("Store the file as this page")
        await drag("dragOver", 900, 20)  # out of the sheet
        await expect(tile(page, B)).not_to_contain_text("Store the file as this page")
        await drop(900, box["y"] + 50)  # beside the pages
        await expect(page.locator(".notice")).to_contain_text("Drop the file on the page that it shows")
        await drop(900, 20)  # on the header, where the browser would open the file
        assert cache.entry(B).type == "failed" and len(page.context.pages) == 1
        await drop(box["x"] + 50, box["y"] + 50)
        await expect(page.locator(".notice").last).to_contain_text("Stored saved.pdf for b.example.com/page")
        assert (cache.entry(B).type, cache.entry(B).review) == ("pdf", "ok")
        await tile(page, C).click()
        await drop(900, 400)
        await expect(page.locator(".notice").last).to_contain_text("Stored saved.pdf for c.example.com/page")
    in_browser(steps)


def test_files_can_be_chosen_in_a_dialog(in_browser, tmp_path, cache, ids):
    (tmp_path / "10.png").write_bytes(png(1100, 300, (255, 255, 255)))
    (tmp_path / "9.png").write_bytes(png(1100, 700, (0, 0, 0)))

    async def steps(page, desk):
        async def choose(*names: str) -> None:
            await page.keyboard.press("f")
            await (await dialogs.get()).set_files([tmp_path / name for name in names])

        page.on("filechooser", (dialogs := asyncio.Queue()).put_nowait)
        await expect(page.locator("text=Store a file")).to_be_visible()
        await choose("10.png", "9.png")
        await expect(page.locator(".notice")).to_have_text(re.compile("Stored 2 files for b.example.com/page"))
        image = Image.open(io.BytesIO(cache.screenshot(cache.entry(B)))).convert("L")
        assert image.height == 1000 and image.getpixel((500, 100)) < 50 < 200 < image.getpixel((500, 900))
        await choose("9.png")
        await expect(page.locator(".notice").last).to_have_text(re.compile("Stored 9.png for b.example.com/page"))
    in_browser(steps, f"#/agent/all/{ids[B]}")


def test_a_page_that_was_saved_with_a_folder_can_be_dropped(in_browser, tmp_path, cache, ids):
    """The browser tells what is in a folder only of real drags, for which these entries stand."""
    page_html = '<h1>The cellar</h1><img src="./saved_files/deep/cellar.png">'

    async def steps(page, desk):
        async def drop(*names: str) -> None:
            await page.evaluate("""([names, html, picture]) => {
                const file = (name, content) => ({
                    isFile: true, name, file: (done) => done(new File([content], name)) });
                const folder = (name, entries) => ({
                    isDirectory: true, name,
                    createReader: () => ({ readEntries: (done) => done(entries.splice(0, 1)) }) }); // some at a time
                const bytes = Uint8Array.from(atob(picture), (letter) => letter.charCodeAt(0));
                const entries = {
                    "saved.html": file("saved.html", html),
                    saved_files: folder("saved_files", [file("a.css", ""), folder("deep", [file("cellar.png", bytes)])]) };
                const items = names.map((name) => ({
                    kind: "file", webkitGetAsEntry: () => entries[name], getAsFile: () => new File([html], name) }));
                const event = new Event("drop", { bubbles: true, cancelable: true });
                event.dataTransfer = { types: ["Files"], items };
                document.querySelector(".loupe").dispatchEvent(event);
            }""", [names, page_html, base64.b64encode(png(600, 900)).decode()], isolated_context=False)

        async def stored() -> int:
            await expect(page.locator(".notice").last).to_contain_text("Stored saved.html for b.example.com/page")
            return Image.open(io.BytesIO(cache.screenshot(cache.entry(B)))).height

        await drop("saved_files")
        await expect(page.locator(".notice")).to_contain_text("drop its HTML file together with the folder")
        await drop("saved.html")
        without = await stored()
        await expect(page.locator(".notice").last).to_contain_text("The pictures and styles of the page are not in the file")
        await drop("saved_files", "saved.html")
        await until_async(lambda: Image.open(io.BytesIO(cache.screenshot(cache.entry(B)))).height > without + 100)
        await expect(page.locator(".notice").last).to_have_text(re.compile("Stored saved.html for b.example.com/page.?$"))
    in_browser(steps, f"#/agent/all/{ids[B]}")


def test_a_picture_of_the_app_cannot_be_dragged(in_browser, ids):
    """Let go over an open page, it would replace what was captured of that."""
    async def steps(page, desk):
        await page.locator(".print > img").wait_for()
        await page.evaluate("""addEventListener("dragstart", (event) => { window.dragged = !event.defaultPrevented; })""",
                            isolated_context=False)
        await page.mouse.move(900, 300)
        await page.mouse.down()
        await page.mouse.move(950, 400, steps=5)
        await page.mouse.up()
        assert await page.evaluate("window.dragged", isolated_context=False) is False
    in_browser(steps, f"#/agent/all/{ids[A]}")


def test_several_pages_can_be_selected(in_browser, cache):
    async def steps(page, desk):
        await expect(page.locator(".tile")).to_have_count(4)
        await page.keyboard.press("ArrowRight")
        await page.keyboard.press("Shift+ArrowRight")
        await expect(page.locator(".top")).to_contain_text("2 pages selected")
        await tile(page, D).click(modifiers=["ControlOrMeta"])
        await expect(page.locator(".top")).to_contain_text("3 pages selected")
        await page.keyboard.press("x")  # flags those of them that have been captured
        await expect(page.locator(".mark.flagged")).to_have_count(2)
        await decided(cache, "flagged", "", "", "flagged")
    in_browser(steps, "#/agent/all")


def test_an_open_page_shows_what_the_judge_sees_of_it(in_browser, ids):
    async def steps(page, desk):
        limit = page.locator(".limit")
        await expect(limit).to_contain_text("The judge sees the screenshot down to here")
        assert await limit.evaluate("line => line.style.top") == "80%"  # 9,600 of 12,000 pixels
        await page.keyboard.press("t")
        await expect(page.locator("pre")).to_contain_text("The first club opened in 1981.")
        await page.click(".citations >> text=Answer 1")
        await expect(page.locator(".answer mark").first).to_have_text("[1]")
        await page.click(".answer .item >> text=a bar")  # leads to the page that it cites
        await expect(page.locator(".about h1")).to_have_text("c.example.com/page")
        await page.keyboard.press("Escape")
        await expect(page.locator(".sheet")).to_be_visible()
        await page.go_back()
        await expect(page.locator(".about h1")).to_have_text("c.example.com/page")
    in_browser(steps, f"#/agent/all/{ids[A]}")


def test_the_answer_is_shown_where_it_cites_the_open_page(in_browser, write_answer, cache):
    filler = "\n".join(f"The club number {number}." for number in range(150))
    write_answer(f"The first club [a]({A}).\n{filler}\nThe second one [b]({B}).")

    async def steps(page, desk):
        await page.click("text=Read on from line 1")
        await expect(page.locator(".answer mark")).to_be_in_viewport()
        await page.keyboard.press("ArrowRight")
        await expect(page.locator(".about h1")).to_have_text("b.example.com/page")
        await expect(page.locator(".answer mark")).to_be_in_viewport()  # and not still at line 1
        await expect(page.locator(".answer mark")).to_have_text("b")
    in_browser(steps, f"#/agent/all/{page_id(A)}")


def test_an_open_pdf_shows_its_pages(in_browser, ids):
    async def steps(page, desk):
        await expect(page.locator(".pane img")).to_have_count(2)
        await expect(page.locator(".pane img").first).to_have_js_property("naturalWidth", 1100)
    in_browser(steps, f"#/agent/all/{ids[D]}")


def test_what_other_programs_change_appears_by_itself(in_browser, cache):
    async def steps(page, desk):
        await expect(page.locator(".tile")).to_have_count(2)
        cache.put_web(B, "The second club is a cellar. " * 120, png(1100, 900))
        await expect(tile(page, B).locator("img.fresh")).to_have_count(1)
        cache.set_reviews({C: "ok"})
        await expect(page.locator(".filters [aria-selected=true]")).to_have_text("To look at 0")
        await page.click("text=All pages")
        await page.click("text=To look at")  # what is done is not listed any more
        await expect(page.locator(".nothing")).to_contain_text("All 4 pages are ready")
        await expect(page.locator(".nothing code")).to_have_text("uv run mind2web2 evaluate agent")
    in_browser(steps)


def test_only_pages_of_the_app_that_can_be_seen_listen_to_the_server(in_browser, cache):
    async def steps(page, desk):
        async def hide(hidden: bool) -> None:
            await page.evaluate("""hidden => {
                Object.defineProperty(document, "hidden", { get: () => hidden, configurable: true });
                document.dispatchEvent(new Event("visibilitychange"));
            }""", hidden, isolated_context=False)

        await expect(page.locator(".tile")).to_have_count(2)
        await hide(True)
        cache.set_reviews({B: "ok"})
        await asyncio.sleep(1.5)
        await expect(tile(page, B).locator(".mark")).to_have_count(0)
        await hide(False)
        await expect(tile(page, B).locator(".mark.accepted")).to_have_count(1)
    in_browser(steps)


def test_an_agent_without_pages_is_shown_as_such(in_browser, tmp_path):
    (tmp_path / "answers" / "empty" / "clubs").mkdir(parents=True)

    async def steps(page, desk):
        await expect(page.locator(".nothing")).to_contain_text("empty has no pages yet")
    in_browser(steps, "#/empty")


def test_an_address_with_an_unknown_agent_leads_to_a_known_one(in_browser):
    async def steps(page, desk):
        await expect(page.locator(".notice")).to_contain_text("There is no agent “nobody”")
        await expect(page.locator(".agent")).to_have_text("agent")
        await expect(page.locator(".tile")).to_have_count(2)
        assert page.url.endswith("/#/agent/attention")
    in_browser(steps, "#/nobody/all/12345678", expected="404")


def test_the_open_page_goes_on_when_the_command_is_started_again(tmp_path, app, cache, write_answer, chromium):
    async def steps(site) -> None:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(channel="chromium")
            page = await browser.new_page()
            async with serving(app) as url:
                await page.goto(url)
                await page.click("text=Capture 1 page in Chrome")
                await expect(page.locator(".tile")).to_contain_text("Waits for you in Chrome")
            await expect(page.locator(".situation")).to_contain_text("The app is not running any more")
            await expect(page.locator(".situation code")).to_have_text("uv run mind2web2 review")
            async with serving(create_app(tmp_path / "cache", tmp_path / "answers", "agent"), int(url.rsplit(":", 1)[1])):
                await expect(page.locator(".situation")).to_have_count(0, timeout=15_000)
                await expect(page.locator(".tile")).to_contain_text("Not captured yet")
            await browser.close()

    with LocalSite({"/cellar": Route(respond=guarded)}) as site:
        write_answer(site.url("/cellar"))
        for url in (A, B, C, D):
            cache.remove(url)
        asyncio.run(steps(site))


def test_a_page_that_asks_for_a_person_is_captured_once_they_have_helped(in_browser, write_answer, cache):
    async def steps(page, desk):
        cellar = page.locator(".tile", has=page.locator(".path:text-is('/cellar')"))
        await page.click("text=Capture 1 page in Chrome")
        await expect(cellar).to_contain_text("Waits for you in Chrome")
        await expect(page.locator(".situation")).to_contain_text("One page waits for you in Chrome.")
        await cellar.click()
        await expect(page.locator(".standing")).to_contain_text("Waits for you in Chrome. The site refused the browser")
        [job] = desk.window.jobs
        await job.tabs[0].page.click("text=I am a person")
        await expect(page.locator(".pane img")).to_be_visible()  # the screenshot, as soon as it is there
        await expect(page.locator(".standing")).to_contain_text("Nothing seems wrong with this page")
        await expect(page.locator(".notice")).to_contain_text("Captured 1 of 1 page")

    with LocalSite({"/cellar": Route(respond=guarded)}) as site:
        write_answer(f"The [cellar]({site.url('/cellar')})")
        for url in (A, B, C, D):
            cache.remove(url)
        in_browser(steps)
        assert cache.text(cache.entry(site.url("/cellar"))).startswith("# The cellar")


def test_a_login_leads_to_another_page_first(in_browser, write_answer, cache):
    def cellar(handler) -> Route:
        return CELLAR if "member=1" in (handler.headers.get("Cookie") or "") else Route(302, headers={"Location": "/login"})

    async def steps(page, desk):
        await page.click(".tile")
        await page.keyboard.press("c")
        await expect(page.locator(".print")).to_contain_text("The site asked to log in")
        [job] = desk.window.jobs
        await job.tabs[0].page.click("form button")
        await expect(page.locator(".standing")).to_contain_text("The tab shows another page than the cited one")
        await job.tabs[0].page.click(OPEN)
        await expect(page.locator(".standing")).to_contain_text("Nothing seems wrong with this page")

    with LocalSite({"/cellar": Route(respond=cellar), "/": Route(body=b"<p>The latest news of the clubs.</p>" * 100),
                    "/login": Route(body=b"<form action=/member><input type=password><button>Log in</button></form>"),
                    "/member": Route(302, headers={"Location": "/", "Set-Cookie": "member=1; path=/"})}) as site:
        write_answer(site.url("/cellar"))
        for url in (A, B, C, D):
            cache.remove(url)
        in_browser(steps)
        assert cache.text(cache.entry(site.url("/cellar"))).startswith("# The cellar")


def test_a_flagged_page_is_captured_when_the_person_says_so(in_browser, write_answer, cache, monkeypatch):
    shown = []
    monkeypatch.setattr(capture_window.CaptureWindow, "show", lambda self, job: shown.append(job) or asyncio.sleep(0))

    async def steps(page, desk):
        await page.click(".tile")
        await page.keyboard.press("c")
        await expect(page.locator(".standing")).to_contain_text("Make the page look as it should")
        [job] = desk.window.jobs
        shown.clear()
        await page.keyboard.press("c")  # leads to the tab
        await until_async(lambda: shown == [job])
        await job.tabs[0].page.evaluate("document.body.innerHTML = '<h1>The prices</h1>'", isolated_context=False)
        await job.tabs[0].page.click(CAPTURE)
        await expect(page.locator(".standing")).to_contain_text("You keep this page as it is")

    with LocalSite({"/tabs": Route(body=b"<h1>The overview</h1>")}) as site:
        write_answer(url := site.url("/tabs"))
        for other in (A, B, C, D):
            cache.remove(other)
        cache.put_web(url, "The overview", png())
        cache.set_reviews({url: "flagged"})
        in_browser(steps)
        assert cache.text(cache.entry(url)).strip() == "# The prices"


def test_a_page_that_waits_can_be_reached_although_it_is_not_listed(in_browser, write_answer, cache, tmp_path, monkeypatch):
    """The capture of another page has led to it meanwhile, and one of the tasks cannot be read."""
    shown = []
    monkeypatch.setattr(capture_window.CaptureWindow, "show", lambda self, job: shown.append(job) or asyncio.sleep(0))
    broken = tmp_path / "cache" / "agent" / "broken" / "index.json"
    broken.parent.mkdir()
    broken.write_text("{")

    async def steps(page, desk):
        await page.click("text=Capture 1 page in Chrome")
        bar = page.locator(".situation.you")
        await expect(bar).to_contain_text("One page waits for you in Chrome.")
        await expect(page.locator(".situation.gone")).to_contain_text("broken: Cannot read")
        cache.put_web(A, CONTENT, png(), final_url=desk.window.jobs[0].url)
        await expect(page.locator(".tile")).to_have_count(0)
        shown.clear()
        await bar.locator("text=Show in Chrome").click()
        await until_async(lambda: shown == desk.window.jobs)
        await bar.locator("text=Stop").click()
        await expect(bar).to_have_count(0)

    with LocalSite({"/refused": Route(403, b"<title>Access denied</title>")}) as site:
        write_answer(f"{A} leads to {site.url('/refused')}")
        for url in (B, C, D):
            cache.remove(url)
        in_browser(steps)


def test_one_capture_can_be_skipped(in_browser, write_answer, cache):
    async def steps(page, desk):
        await page.keyboard.press("ControlOrMeta+a")
        await page.keyboard.press("c")
        await expect(page.locator(".tile >> text=Waits for you in Chrome")).to_have_count(2)
        await page.click(".tile >> nth=1")
        await page.keyboard.press("s")
        await expect(page.locator(".standing")).to_contain_text("Not captured yet")
        assert [job.state for job in desk.window.jobs] == ["waiting", "skipped"]

    with LocalSite({"/refused": Route(403, b"<title>Access denied</title>")}) as site, LocalSite(
            {"/refused": Route(403, b"<title>Access denied</title>")}) as other:
        write_answer(f"{site.url('/refused')} {other.url('/refused')}")
        for url in (A, B, C, D):
            cache.remove(url)
        in_browser(steps)


def test_captures_can_be_stopped(in_browser, write_answer, cache, caplog):
    async def steps(page, desk):
        await page.click("text=Capture 1 page in Chrome")
        await expect(page.locator(".tile")).to_contain_text("Waits for you in Chrome")
        await page.click("text=Stop")
        await expect(page.locator(".notice")).to_contain_text("Captured 0 of 1 page, 1 skipped")
        await expect(page.locator(".situation")).to_have_count(0)

    caplog.set_level(logging.WARNING)
    with LocalSite({"/refused": Route(403, b"<title>Access denied</title>")}) as site:
        write_answer(site.url("/refused"))
        for url in (A, B, C, D):
            cache.remove(url)
        in_browser(steps)
        assert cache.entry(site.url("/refused")) is None
