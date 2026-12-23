"""Cache Manager: what its API lists and changes, how captures and batches proceed, and who may use it."""
from __future__ import annotations

import base64
import io
import json
from pathlib import Path

import pytest
from PIL import Image
from fastapi.testclient import TestClient

from cache_manager_web.backend.app import ANY_ADDRESS, LOOPBACK_HOSTS, create_app
from cache_manager_web.backend.issues import issue_in_text
from judging import png
from mind2web2.utils.cache_filesys import CacheFileSys
from mind2web2.utils.page_info_retrieval import html_to_markdown

A, B, C = "https://example.com/a", "https://example.com/b", "https://example.com/c"
EXTENSION = {"Origin": "chrome-extension://abcdefghijklmnopabcdefghijklmnop"}


@pytest.fixture
def cache(tmp_path) -> CacheFileSys:
    """The cache of the task "task" of the agent "agent"."""
    return CacheFileSys(tmp_path / "cache" / "agent" / "task")


@pytest.fixture
def client(tmp_path) -> TestClient:
    """The page's client; it opens the folder "agent" when it is first used."""
    return Client(tmp_path / "cache" / "agent")


class Client(TestClient):
    def __init__(self, folder: Path):
        super().__init__(create_app(answers_dir=folder.parent.parent / "answers"), base_url="http://127.0.0.1:8000")
        self.folder = folder
        self.events: list[dict] = []  # those that an open page has been sent
        session = self.app.state.session
        session.publish = lambda event, **data: self.events.append({"type": event, **data})

    def open(self, folder: Path | None = None) -> dict:
        return self.post("/api/load", json={"path": str(folder or self.folder)}).raise_for_status().json()

    def rows(self) -> dict[str, dict]:
        return {row["url"]: row for row in self.get("/api/tasks/task/urls").raise_for_status().json()["urls"]}

    def states(self) -> dict[str, tuple[str, str, str]]:
        """Each page of the task: its type, the severity of its issue, and its review state."""
        return {url: (row["content_type"], row["severity"], row["reviewed"]) for url, row in self.rows().items()}

    def edit(self, action: str, url: str) -> int:
        return self.post(f"/api/{action}/task", json={"url": url}).status_code

    def capture(self, url: str, text: str = "Captured in the browser", **options):
        return self.post("/api/capture", headers=EXTENSION, json={
            "task_id": "task", "url": url, "html": f"<html><body><p>{text}</p></body></html>",
            "screenshot": [base64.b64encode(png()).decode()] * 2, **options})

    def upload(self, kind: str, url: str, data: bytes, **options):
        return self.post(f"/api/upload-{kind}/task", params={"url": url, **options}, files={"file": ("f", data)})

    def batch(self) -> tuple[str, int, int] | None:
        """The page the batch waits for, and how many of its pages are done and in total."""
        status = self.get("/api/capture/batch/status").json()
        return (status["current"]["url"], status["completed"], status["total"]) if status["active"] else None


# ------------------------------------------------------------------ what is listed

def test_pages_are_listed_with_what_is_wrong_with_them(cache, client):
    cache.put_web(A, "An article about CAPTCHAs", png())
    cache.put_web(B, "Access denied", png(), final_url="https://example.com/login")
    cache.put_pdf("https://www.example.com/paper.pdf?page=2", b"%PDF-1.4")
    cache.record_failure(C, "blocked: HTTP 403", blocked=True)
    cache.set_pending("https://example.com/d")

    overview = client.open()
    assert (overview["agent_name"], overview["loaded_tasks"]) == ("agent", 1)
    assert overview["tasks"] == [{"task_id": "task", "total_urls": 5, "web_urls": 2, "pdf_urls": 1, "failed_urls": 1,
                                  "pending_urls": 1, "issue_count": 4, "issue_severity": "definite",
                                  "issue_reviewed_count": 0}]
    assert {(issue["url"], issue["severity"]) for issue in overview["issues"]} == {
        (A, "possible"), (B, "definite"), (C, "definite"), ("https://example.com/d", "definite")}

    rows = client.rows()
    assert {url: row["issues"] for url, row in rows.items()} == {
        A: ["captcha"], B: ["access denied"], C: ["capture failed: blocked: HTTP 403"],
        "https://example.com/d": ["not captured yet"], "https://www.example.com/paper.pdf?page=2": []}
    assert rows[C]["failure"] == {"reason": "blocked: HTTP 403", "blocked": True, "attempts": 1}
    assert rows[B]["final_url"] == "https://example.com/login"
    paper = rows["https://www.example.com/paper.pdf?page=2"]
    assert (paper["domain"], paper["path"]) == ("example.com", "/paper.pdf?page=2")

    content = lambda url, part: client.get(f"/api/content/task/{part}", params={"url": url})
    assert content(B, "text").text == "Access denied"
    assert content(B, "screenshot").content == cache.screenshot(cache.entry(B))
    assert content(paper["url"], "pdf").content == b"%PDF-1.4"
    assert {content(url, part).status_code for url, part in [(C, "text"), (A, "pdf"), ("https://example.com/x", "text")]
            } == {404}


def test_what_an_evaluation_or_a_crawl_stores_meanwhile_is_listed(cache, client):
    cache.set_pending(A)
    client.open()
    cache.put_web(A, "Captured by an evaluation", png())
    cache.record_failure(B, "HTTP 503")
    assert client.states() == {A: ("web", "", ""), B: ("failed", "definite", "")}
    assert len(client.get("/api/tasks").json()["issues"]) == 1


def test_a_task_whose_cache_cannot_be_read_or_is_empty_is_left_out(cache, client):
    cache.put_web(A, "page", png())
    (client.folder / "empty").mkdir()
    (client.folder / "broken").mkdir()
    (client.folder / "broken" / "index.json").write_text("{not json")
    overview = client.open()
    assert ([task["task_id"] for task in overview["tasks"]], overview["total_tasks"]) == (["task"], 3)


def test_entries_of_an_old_index_with_unusual_urls_are_listed_and_can_be_captured(cache, client):
    urls = ["https://www.example.com/a?utm_source=chatgpt.com", "http://[broken"]
    cache.task_dir.mkdir(parents=True)
    cache.index_file.write_text(json.dumps(dict.fromkeys(urls, "web")))
    client.open()
    assert client.states() == {url: ("web", "definite", "") for url in urls}  # their files are missing
    assert client.post("/api/capture/batch/start").json() == {"total": 2}
    assert [client.capture(url, batch=True).status_code for url in urls] == [200, 200]
    assert client.batch() is None and set(client.states()) == set(urls)


def test_the_answers_of_a_task_are_shown(tmp_path, cache, client):
    cache.put_web(A, "page", png())
    client.open()
    assert client.get("/api/answers/task").json() == {"files": []}
    folder = tmp_path / "answers" / "agent" / "task"
    folder.mkdir(parents=True)
    for name in ("answer_10.md", "answer_2.md", "notes.md"):
        (folder / name).write_text(f"{name}: {A}")
    assert client.get("/api/answers/task").json() == {"files": [
        {"name": name, "content": f"{name}: {A}"} for name in ("answer_2.md", "answer_10.md")]}


# ------------------------------------------------------------------ edits

def test_a_flagged_page_is_a_definite_issue_until_it_is_accepted_or_captured(cache, client):
    stored = cache.put_web(A, "page a", png())
    client.open()
    assert client.edit("flag", "http://www.example.com/a/") == 200  # any spelling names the page
    assert client.states() == {A: ("web", "definite", "")} and client.rows()[A]["issues"] == ["flagged"]
    assert cache.lookup(A).version == stored.version  # evaluation still uses it
    assert client.edit("review", A) == 200
    assert client.states() == {A: ("web", "", "ok")}
    client.edit("flag", A)
    client.capture(A)
    assert client.states() == {A: ("web", "", "fixed")}
    assert client.edit("flag", B) == client.edit("review", B) == 404


def test_a_reset_page_is_listed_as_not_captured(cache, client):
    cache.put_web(A, "page a", png())
    cache.record_failure(B, "HTTP 503")
    client.open()
    assert client.edit("reset", A) == client.edit("reset", B) == 200
    assert client.states() == {url: ("pending", "definite", "") for url in (A, B)}
    assert cache.lookup(A) is None and cache.lookup(B) is None  # evaluation captures both
    assert client.edit("reset", A) == 409


def test_pages_can_be_added_renamed_and_deleted(cache, client):
    cache.put_web(A, "page a", png())
    client.open()
    assert client.post("/api/urls/task", json={"url": " example.com/b "}).json() == {"ok": True, "url": B}
    assert client.edit("urls", "http://www.example.com/b/") == client.edit("urls", A + "#top") == 409  # listed already
    assert client.edit("urls", "not a url") == client.edit("urls", "javascript:alert(1)") == 400

    rename = lambda old, new: client.post("/api/urls/task/rename", json={"old_url": old, "new_url": new})
    assert rename(A, C).json() == {"ok": True, "url": C}
    assert (rename(C, B).status_code, rename(A, B).status_code, rename(C, "x").status_code) == (409, 404, 400)
    assert cache.text(cache.lookup(C)) == "page a"

    delete = lambda url: client.delete("/api/urls/task", params={"url": url}).status_code
    assert (delete(B), delete(B), delete(C)) == (200, 404, 200)
    assert client.states() == {}


# ------------------------------------------------------------------ captures by hand

def test_a_capture_is_stored_as_the_crawler_stores_a_page(cache, client):
    cache.record_failure(A, "HTTP 503")
    client.open()
    html = "<html><body><h1>Title</h1><p>Some <b>bold</b> text.</p><script>hidden()</script></body></html>"
    assert client.capture(A + "/", html=html, actual_url=B).json() == {"ok": True, "url": A}
    page = cache.lookup(A)
    assert cache.text(page) == html_to_markdown(html) == "# Title\n\nSome bold text.\n"
    with Image.open(io.BytesIO(cache.screenshot(page))) as screenshot:
        assert (screenshot.format, screenshot.size) == ("JPEG", (40, 60))  # of two parts of 40 x 30
    assert (page.review, page.final_url, cache.lookup(B)) == ("fixed", B, page)
    assert client.events == [{"type": "capture_complete", "task_id": "task", "url": A}]
    assert client.capture(C).status_code == 404  # deleted since it was selected
    assert client.capture(A, screenshot=["?"]).status_code == client.capture(A, screenshot=[]).status_code == 422


def test_an_incomplete_capture_stays_a_definite_issue(cache, client):
    cache.record_failure(A, "HTTP 503")
    client.open()
    assert "has no text" in client.capture(A, "").json()["warning"]  # captured before it rendered
    assert client.states() == {A: ("web", "definite", "")}
    assert "only the visible part" in client.capture(A, visible_part_only=True).json()["warning"]
    assert client.states() == {A: ("web", "definite", "")} and client.rows()[A]["issues"] == ["flagged"]
    assert ["warning" in event for event in client.events] == [True, True]
    assert "warning" not in client.capture(A).json()
    assert client.states() == {A: ("web", "", "fixed")}


def test_the_extension_captures_the_page_that_is_selected(cache, client):
    cache.record_failure(A, "HTTP 503")
    client.open()
    target = lambda: client.get("/api/capture/target").json()
    assert target() == {"active": False}
    select = lambda url: client.post("/api/capture/target", json={"task_id": "task", "url": url}).status_code
    assert (select(A), select(B)) == (200, 404)
    assert target() == {"active": True, "task_id": "task", "url": A}


def test_a_pdf_can_be_uploaded_for_a_page(cache, client):
    cache.record_failure(A, "HTTP 503")
    client.open()
    assert client.upload("pdf", A, b"<html>Log in to read this paper</html>").status_code == 422
    assert client.states() == {A: ("failed", "definite", "")}
    assert client.upload("pdf", A, b"%PDF-1.4 a paper", actual_url="https://cdn.example.org/a.pdf").json()["url"] == A
    assert client.states() == {A: ("pdf", "", "fixed")}
    assert cache.lookup("https://cdn.example.org/a.pdf").url == A


def test_a_page_saved_as_mhtml_can_be_uploaded(cache, client, chromium):
    cache.record_failure(A, "HTTP 503")
    client.open()
    mhtml = (b"MIME-Version: 1.0\r\nContent-Type: multipart/related; boundary=b\r\n\r\n--b\r\n"
             b"Content-Type: text/html\r\n\r\n<html><body><p>Saved page</p></body></html>\r\n--b--\r\n")
    assert client.upload("mhtml", A, b"not a saved page").status_code == 422
    assert client.upload("mhtml", A, mhtml).json() == {"ok": True, "url": A}
    page = cache.lookup(A)
    assert (cache.text(page), page.review) == ("Saved page\n", "fixed")
    assert cache.screenshot(page).startswith(b"\xff\xd8")


# ------------------------------------------------------------------ batches

def test_a_batch_captures_every_page_that_needs_it(cache, client):
    cache.put_web("https://example.com/fine", "fine", png())
    cache.put_web("https://example.com/suspicious", "captcha", png())
    for url in (A, B, C):
        cache.record_failure(url, "HTTP 503")
    cache.set_review(C, "ok")
    client.open()
    assert client.post("/api/capture/batch/start").json() == {"total": 2} and client.batch() == (A, 0, 2)
    assert client.capture("https://example.com/fine").json()["ok"]  # by hand, which does not advance the batch
    assert client.capture(A, "", batch=True).json() == {"ok": True, "url": A}  # a person looks at it anyway
    assert client.batch() == (B, 1, 2)
    skip = lambda url: client.post("/api/capture/batch/skip", json={"task_id": "task", "url": url}).status_code
    assert (skip(A), skip(B)) == (409, 200)
    assert client.batch() is None
    states = client.states()
    assert (states[A], states[B]) == (("web", "definite", "recaptured"), ("failed", "definite", ""))
    assert [event["type"] for event in client.events] == [
        "batch_started", "capture_complete", "capture_complete", "batch_progress", "batch_complete"]
    assert client.post("/api/capture/batch/start").json() == {"total": 1}  # B; a person has to look at A


def test_a_batch_leaves_out_the_pages_a_person_deals_with_meanwhile(cache, client):
    urls = [f"https://example.com/{i}" for i in range(6)]
    for url in urls:
        cache.record_failure(url, "HTTP 503")
    client.open()
    client.post("/api/capture/batch/start")
    client.capture(urls[1])
    client.upload("pdf", urls[2], b"%PDF-1.4")
    client.edit("review", urls[3])
    client.delete("/api/urls/task", params={"url": urls[4]})
    assert client.batch() == (urls[0], 0, 6)
    client.capture(urls[0], batch=True)
    assert client.batch() == (urls[5], 5, 6)
    client.post("/api/urls/task/rename", json={"old_url": urls[5], "new_url": A})
    assert client.batch() is None


def test_a_batch_capture_never_replaces_what_a_person_stored(cache, client):
    for url in (A, B):
        cache.record_failure(url, "HTTP 503")
    client.open()
    client.post("/api/capture/batch/start")
    client.upload("pdf", A, b"%PDF-1.4 by hand")  # while the batch's tab loads the page
    assert client.capture(A, batch=True).status_code == 409
    assert client.upload("pdf", A, b"%PDF-1.4 by the batch", batch=True).status_code == 409
    assert cache.pdf(cache.lookup(A)) == b"%PDF-1.4 by hand" and client.batch() == (B, 1, 2)
    assert client.post("/api/capture/batch/stop").json() == {"ok": True}
    assert client.batch() is None and client.capture(B, batch=True).status_code == 409


def test_loading_the_same_folder_keeps_the_batch_and_another_one_stops_it(tmp_path, cache, client):
    cache.record_failure(A, "HTTP 503")
    CacheFileSys(tmp_path / "cache" / "other" / "task").record_failure(B, "HTTP 503")
    client.open()
    client.post("/api/capture/batch/start")
    client.post("/api/capture/target", json={"task_id": "task", "url": A})
    client.open(tmp_path / "cache" / "other" / ".." / "agent")
    assert client.batch() == (A, 0, 1) and client.get("/api/capture/target").json()["active"]
    assert client.post("/api/load", json={"path": str(tmp_path / "missing")}).status_code == 400
    assert client.batch() == (A, 0, 1)
    client.open(tmp_path / "cache" / "other")
    assert client.batch() is None and not client.get("/api/capture/target").json()["active"]
    assert set(client.states()) == {B}


# ------------------------------------------------------------------ issues in a page's text

@pytest.mark.parametrize("text, expected", [
    ("Access  denied.\nYou don't have permission to access this server.", ("definite", ["access denied"])),
    ("Enable JavaScript and cookies to continue", ("definite", [
        "bot check or access denied ('Enable JavaScript and cookies to continue')"])),  # as the crawler sees it
    ("You have been blocked. Please solve the captcha.", ("definite", ["you have been blocked", "captcha"])),
    ("Cloudflare reported an outage today. " + "The rest of the article follows. " * 100, ("possible", ["cloudflare"])),
    ("404 Not Found", ("possible", ["404 not found"])),
    ("  \n", ("definite", ["empty content"])),
    ("An ordinary page.", None),
])
def test_the_issue_of_a_page_is_judged_by_its_text(text, expected):
    assert issue_in_text(text) == expected


# ------------------------------------------------------------------ requests from other web pages

def test_requests_from_other_web_pages_are_refused(client):
    stop = lambda **headers: client.post("/api/capture/batch/stop", headers=headers).status_code
    assert (stop(Origin="https://evil.example"), stop(Origin="null")) == (403, 403)
    assert (stop(Origin="http://127.0.0.1:8000"), stop(**EXTENSION), stop()) == (200, 200, 200)
    status = lambda host: client.get("/api/status", headers={"Host": host}).status_code
    assert (status("localhost:8000"), status("[::1]:8000"), status("LOCALHOST")) == (200, 200, 200)
    assert (status("evil.example:8000"), status("192.168.1.5:8000")) == (403, 403)  # DNS rebinding

    response = client.get("/api/status", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in response.headers  # that page cannot read it
    for response in (client.get("/"), client.get("/api/status"), client.get("/api/status", headers={"Host": "evil"})):
        assert response.headers["content-security-policy"] == "frame-ancestors 'self'"


def test_a_server_on_every_interface_answers_for_ip_addresses_but_no_other_names():
    app = create_app(allowed_hosts=[*LOOPBACK_HOSTS, ANY_ADDRESS])
    client = TestClient(app, base_url="http://192.168.1.5:8000")
    status = lambda host: client.get("/api/status", headers={"Host": host}).status_code
    assert (status("192.168.1.5:8000"), status("[fe80::1]:8000"), status("rebind.evil.example")) == (200, 200, 403)
