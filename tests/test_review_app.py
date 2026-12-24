"""The app of ``mind2web2 review``: what its server answers, and what a person sees and does in the browser."""
from __future__ import annotations

import asyncio
import io
import json
import logging
import signal
import subprocess
import sys
import urllib.request
from contextlib import asynccontextmanager

import pytest
import uvicorn
from fastapi.testclient import TestClient
from patchright.async_api import async_playwright, expect
from PIL import Image

from judging import pdf_bytes, png
from local_site import LocalSite, Route
from mind2web2 import capture_window
from mind2web2.cli import main
from mind2web2.review_app.server import create_app
from mind2web2.utils import page_info_retrieval
from mind2web2.utils.cache_filesys import CacheFileSys

A, B, C, D = (f"https://{letter}.example.com/page" for letter in "abcd")
ANSWER = f"""# Clubs
- The **first** club opened in 1981. [1]
- The second one is [a cellar]({B}), and the third [a bar]({C}) with a menu [4].

[1]: {A}
[4]: {D}
"""
CHECK = "Verify you are not a robot"


@pytest.fixture
def cache(tmp_path) -> CacheFileSys:
    """The cache of a task: A is ready, B was refused, C shows a check, and D is a PDF."""
    answer = tmp_path / "answers" / "agent" / "clubs" / "answer_1.md"
    answer.parent.mkdir(parents=True)
    answer.write_text(ANSWER)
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


def test_no_other_file_is_sent(client, cache):
    file = cache.entry(A).file
    for path in ("clubs/index/text", f"clubs/{file}/sizes", f"other/{file}/text", f"clubs/{cache.entry(D).file}/pages/2",
                 "clubs/..%2F..%2Findex/text"):
        assert client.get(f"/files/agent/{path}").status_code == 404, path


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

    assert store(("saved.pdf", pdf_bytes("The cellar"))).status_code == 204
    assert (cache.entry(B).type, cache.entry(B).review) == ("pdf", "ok")
    assert store(("1.png", png(1100, 700)), ("2.png", png(1100, 500))).status_code == 204
    with Image.open(io.BytesIO(cache.screenshot(cache.entry(B)))) as image:
        assert image.size == (1100, 1200)
    refused = store(("archive.zip", b"PK"))
    assert (refused.status_code, refused.json()["detail"]) == (
        422, "archive.zip is neither a PDF nor a page saved as MHTML or HTML")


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


def test_the_command_says_which_agents_there_are(tmp_path, cache, capsys):
    folders = ("--cache-dir", str(tmp_path / "cache"), "--answers-dir", str(tmp_path / "answers"))
    assert main(["review", "nobody", *folders]) == 1
    assert "No agent 'nobody'" in (error := capsys.readouterr().err) and error.endswith("Agents: agent\n")
    assert main(["review", "--cache-dir", str(tmp_path / "x"), "--answers-dir", str(tmp_path / "y")]) == 1
    assert "No agent has answers in" in capsys.readouterr().err


# ------------------------------------------------------------------ the app in the browser


@pytest.fixture
def in_browser(app, chromium):
    """Runs ``steps(page, desk)`` with the app open at an address, and fails if the page reports an error."""
    def run(steps, address: str = "") -> None:
        async def main() -> None:
            async with serving(app) as url, async_playwright() as playwright:
                browser = await playwright.chromium.launch(channel="chromium")
                page = await browser.new_page(viewport={"width": 1280, "height": 800}, reduced_motion="reduce")
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
                await page.goto(f"{url}/{address}")
                async with asyncio.timeout(60):
                    await steps(page, app.state.desk)
                assert errors == []
                await browser.close()
        asyncio.run(main())
    return run


@asynccontextmanager
async def serving(app):
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="warning", timeout_graceful_shutdown=1))
    running = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        await app.state.desk.close()
        server.should_exit = True
        await running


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
        assert cache.entry(B).review == "ok"
        await page.keyboard.press("Escape")
        await expect(tile(page, B).locator(".mark.accepted")).to_have_count(1)  # it stays listed for now
        await page.keyboard.press("z")
        await expect(tile(page, B).locator(".mark")).to_have_count(0)
        assert cache.entry(B).review == ""
    in_browser(steps)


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
        assert [cache.entry(url).review for url in (A, B, C, D)] == ["flagged", "", "", "flagged"]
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
        cache.set_review(C, "ok")
        await expect(page.locator(".filters [aria-selected=true]")).to_have_text("To look at 0")
        await page.click("text=All pages")
        await page.click("text=To look at")  # what is done is not listed any more
        await expect(page.locator(".nothing")).to_contain_text("All 4 pages are ready")
        await expect(page.locator(".nothing code")).to_have_text("uv run mind2web2 evaluate agent")
    in_browser(steps)


def test_a_page_that_asks_for_a_person_is_captured_once_they_have_helped(in_browser, tmp_path, cache):
    def club(handler) -> Route:
        if "passed=1" in (handler.headers.get("Cookie") or ""):
            return Route(body=b"<h1>The cellar</h1>" + b"<p>The second club is a cellar.</p>" * 200)
        return Route(403, b"<title>Are you a robot?</title><button onclick=\"document.cookie = 'passed=1; path=/'; "
                          b"location.reload()\">I am a person</button>")

    async def steps(page, desk):
        cellar = page.locator(".tile", has=page.locator(".path:text-is('/cellar')"))
        await page.click("text=Capture 1 page in Chrome")
        await expect(cellar).to_contain_text("Waits for you in Chrome")
        await expect(page.locator(".situation")).to_contain_text("One page waits for you in Chrome.")
        await cellar.click()
        await expect(page.locator(".standing")).to_contain_text("the site asks for a person")
        [job] = desk.jobs("agent")
        await job.tab.page.click("text=I am a person")
        await expect(page.locator(".pane img")).to_be_visible()  # the screenshot, as soon as it is there
        await expect(page.locator(".standing")).to_contain_text("Nothing seems wrong with this page")
        await expect(page.locator(".notice")).to_contain_text("Captured 1 of 1 page")

    with LocalSite({"/cellar": Route(respond=club)}) as site:
        (tmp_path / "answers" / "agent" / "clubs" / "answer_1.md").write_text(f"The [cellar]({site.url('/cellar')})")
        for url in (A, B, C, D):
            cache.remove(url)
        in_browser(steps)
        assert cache.text(cache.entry(site.url("/cellar"))).startswith("# The cellar")


def test_a_flagged_page_is_captured_when_the_person_says_so(in_browser, tmp_path, cache):
    async def steps(page, desk):
        await page.click(".tile")
        await page.keyboard.press("c")
        await expect(page.locator(".standing")).to_contain_text("Make it look as it should")
        [job] = desk.jobs("agent")
        await job.tab.page.evaluate("document.body.innerHTML = '<h1>The prices</h1>'", isolated_context=False)
        await page.keyboard.press("Enter")
        await expect(page.locator(".standing")).to_contain_text("You keep this page as it is")

    with LocalSite({"/tabs": Route(body=b"<h1>The overview</h1>")}) as site:
        url = site.url("/tabs")
        (tmp_path / "answers" / "agent" / "clubs" / "answer_1.md").write_text(url)
        for other in (A, B, C, D):
            cache.remove(other)
        cache.put_web(url, "The overview", png())
        cache.set_review(url, "flagged")
        in_browser(steps)
        assert cache.text(cache.entry(url)).strip() == "# The prices"


def test_captures_can_be_stopped(in_browser, tmp_path, cache, caplog):
    async def steps(page, desk):
        await page.click("text=Capture 1 page in Chrome")
        await expect(page.locator(".tile")).to_contain_text("Waits for you in Chrome")
        await page.click("text=Stop")
        await expect(page.locator(".notice")).to_contain_text("Captured 0 of 1 page, 1 skipped")
        await expect(page.locator(".situation")).to_have_count(0)

    caplog.set_level(logging.WARNING)
    with LocalSite({"/refused": Route(403, b"<title>Access denied</title>")}) as site:
        (tmp_path / "answers" / "agent" / "clubs" / "answer_1.md").write_text(site.url("/refused"))
        for url in (A, B, C, D):
            cache.remove(url)
        in_browser(steps)
        assert cache.entry(site.url("/refused")) is None
