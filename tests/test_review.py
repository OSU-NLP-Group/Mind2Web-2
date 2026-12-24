"""What is listed of an agent's captured pages, what seems wrong with them, and what can be done about it."""
from __future__ import annotations

import pytest

from judging import CONTENT, pdf_bytes, png
from mind2web2.review import AgentPages, PageNotFound, find_in_page
from mind2web2.utils.cache_filesys import CacheFileSys
from mind2web2.utils.page_info_retrieval import Capture

A, B, C = "https://a.example.com/", "https://b.example.com/page", "https://c.example.com/page"


@pytest.fixture
def cache(tmp_path) -> CacheFileSys:
    return CacheFileSys(tmp_path / "cache" / "agent" / "task")


@pytest.fixture
def pages(tmp_path) -> AgentPages:
    return AgentPages("agent", tmp_path / "cache", tmp_path / "answers")


@pytest.fixture
def write_answer(tmp_path):
    def write(run: int, text: str, task_id: str = "task") -> None:
        path = tmp_path / "answers" / "agent" / task_id / f"answer_{run}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return write


def listed(pages: AgentPages) -> dict:
    return {page.url: (page.status, page.needs_attention, page.cited_by) for page in pages.pages("task")}


def test_pages_are_listed_as_the_answers_cite_them(cache, pages, write_answer):
    write_answer(1, f"First {B}, then http://www.a.example.com .")
    write_answer(2, f"Only {A} and {C}")
    cache.put_web(A, CONTENT, png())
    cache.put_pdf("https://uncited.example.com/paper", pdf_bytes("A paper"))
    cache.record_failure(B, "blocked: HTTP 403", blocked=True)
    assert pages.task_ids() == ["task"]
    assert list(listed(pages).items()) == [
        (B, ("refused", True, (1,))), (A, ("ready", False, (1, 2))), (C, ("pending", True, (2,))),
        ("https://uncited.example.com/paper", ("ready", False, ()))]
    [page] = pages.find("http://a.example.com")  # any spelling names the page
    assert {run: [passage.line.text for passage in found] for run, found in pages.passages(page).items()} == {
        1: [f"First {B}, then http://www.a.example.com ."], 2: [f"Only {A} and {C}"]}


def test_what_other_programs_change_is_listed(cache, pages, write_answer):
    write_answer(1, A)
    assert listed(pages) == {A: ("pending", True, (1,))}
    cache.put_web(A, CONTENT, png())
    assert listed(pages) == {A: ("ready", False, (1,))}
    write_answer(1, f"{A} and {B}")
    assert listed(pages) == {A: ("ready", False, (1,)), B: ("pending", True, (1,))}


def test_a_page_is_not_missing_if_the_capture_of_another_one_was_redirected_to_it(cache, pages, write_answer):
    write_answer(1, f"{A} leads to {B}")
    write_answer(2, B)
    cache.put_web(A, CONTENT, png(), final_url=B)
    for own_entry in (lambda: None, lambda: cache.add(B), lambda: cache.record_failure(B, "blocked: HTTP 403")):
        own_entry()  # which evaluation does not use
        assert listed(pages) == {A: ("ready", False, (1, 2))}
        [page] = pages.find(B)
        assert page.url == A and pages.passages(page).keys() == {1, 2}
    cache.put_web(B, CONTENT, png())
    assert listed(pages) == {A: ("ready", False, (1,)), B: ("ready", False, (1, 2))}


def test_a_line_that_cites_a_page_at_two_addresses_is_one_passage(cache, pages, write_answer):
    write_answer(1, f"See {A} or {B}.\nThe first is {A}.")
    cache.put_web(A, CONTENT, png(), final_url=B)
    [page] = pages.find(B)
    assert [passage.line.number for passage in pages.passages(page)[1]] == [1, 2]


def test_a_page_that_is_listed_under_another_one_afterwards_is_found(pages, write_answer):
    write_answer(1, f"{A} leads to {B}")
    [first, second] = pages.pages("task")
    pages.store(first, Capture(text=CONTENT, screenshot=[png()], final_url=B))
    assert [page.url for page in pages.now([first, second])] == [A, A]
    assert pages.store(second, Capture(error="HTTP 503")).url == A


def test_a_page_keeps_its_id_when_another_one_is_listed_in_its_place(cache, pages, write_answer, tmp_path):
    write_answer(1, f"{A} leads to {B}")
    [first, second] = pages.pages("task")
    cache.put_web(A, CONTENT, png(), final_url=B)
    for known in (pages, AgentPages("agent", tmp_path / "cache", tmp_path / "answers")):
        assert [page.url for page in known.by_ids([second.id, first.id])] == [A, A]
        [listed] = known.find(second.id)
        assert listed.url == A and known.meant(first.id, listed) == known.meant(A, listed) == listed
        for reference in (second.id, "http://b.example.com/page/"):
            itself = known.meant(reference, listed)
            assert (itself.id, itself.url, itself.status) == (second.id, B, "pending")
    pages.store(itself, Capture(pdf=pdf_bytes("Page b")), confirmed=True)
    assert listed_status(pages) == {A: "ready", B: "accepted"}


def test_a_capture_does_not_replace_what_somebody_has_decided_meanwhile(cache, pages, write_answer):
    write_answer(1, A)
    [before] = pages.find(A)
    capture = Capture(text="Access denied", screenshot=[png()], final_url=A)
    [kept] = pages.decide({before: "accept"})
    assert pages.store(before, capture).status == "accepted" and cache.lookup(A) is None
    pages.store(before, Capture(pdf=pdf_bytes("The page")), confirmed=True)
    assert pages.store(before, capture).entry.type == pages.store(kept, capture).entry.type == "pdf"
    [now] = pages.find(A)
    assert pages.store(now, capture).status == "check"  # which was asked for after the decision
    assert pages.store(before, capture, confirmed=True).status == "accepted"


def listed_status(pages: AgentPages) -> dict:
    return {page.url: page.status for page in pages.pages("task")}


def test_an_id_names_a_page_of_one_task(pages, write_answer, tmp_path):
    write_answer(1, A)
    write_answer(1, A, task_id="other")
    found = pages.find(A)
    assert AgentPages("agent", tmp_path / "cache", tmp_path / "answers").by_ids([found[1].id, found[0].id]) == found[::-1]
    assert [page.task_id for page in found] == ["other", "task"] and len({page.id for page in found}) == 2
    assert pages.find(found[1].id) == [found[1]] and pages.find(A, ["task"]) == [found[1]]
    with pytest.raises(PageNotFound, match="'agent' has the ID or the URL 'nothing'"):
        pages.find("nothing")


def test_a_decision_holds_until_the_page_is_captured_again(cache, pages):
    cache.record_failure(A, "HTTP 503")
    [page] = pages.find(A)
    assert (page.status, page.needs_attention) == ("failed", True)
    [page] = pages.decide({page: "flag"})
    assert page.status == "failed"  # it is to be captured again anyway
    [page] = pages.decide({page: "accept"})
    assert (page.status, page.needs_attention) == ("accepted", False)
    assert pages.store(page, Capture(error="HTTP 503")).status == "accepted"
    page = pages.store(page, Capture(text=CONTENT, screenshot=[png()], final_url=A))
    assert (page.status, page.needs_attention) == ("ready", False)
    [page] = pages.decide({page: "flag"})
    assert (page.status, page.needs_attention) == ("flagged", True) and cache.lookup(A) is not None  # used until then
    page = pages.store(page, Capture(error="blocked: HTTP 403", blocked=True))
    assert page.status == "flagged" and cache.lookup(A).stored  # what is stored is better than nothing
    assert pages.decide({page: "clear"})[0].status == "ready"


def test_a_pdf_that_cannot_be_read_needs_attention(cache, pages):
    cache.put_pdf(A, pdf_bytes("A paper")[:300])
    [page] = pages.find(A)
    assert (page.status, page.finding.message) == ("failed", "The PDF cannot be read")


def test_what_a_person_has_seen_is_accepted_although_something_seems_wrong(pages, write_answer):
    write_answer(1, A)
    capture = Capture(text="Access denied", screenshot=[png()], final_url=A)
    [page] = pages.find(A)
    assert pages.store(page, capture).status == "check"
    page = pages.store(page, capture, confirmed=True)
    assert page.status == "accepted"
    assert pages.store(page, Capture(pdf=pdf_bytes("A paper"))).status == "ready"


def test_a_page_that_was_never_captured_can_be_accepted(cache, pages, write_answer):
    write_answer(1, A)
    [page] = pages.find(A)
    assert pages.decide({page: "accept"})[0].status == "accepted"
    assert cache.lookup(A) is None  # evaluation still captures it


def test_pages_can_be_added_and_removed(cache, pages):
    added = pages.add("task", " b.example.com/page ")
    assert (added.url, added.status) == (B, "pending")
    assert pages.add("task", "http://www.b.example.com/page/") == added  # listed already
    cache.put_web(A, CONTENT, png())
    [page] = pages.find(A)
    assert pages.add("task", A) == page and cache.lookup(A).stored
    for wrong in ("not a url", "javascript:alert(1)"):
        with pytest.raises(ValueError, match="not the URL of a web page"):
            pages.add("task", wrong)
    assert (pages.remove(page), pages.remove(page)) == (True, False)
    assert list(listed(pages)) == [B]


@pytest.mark.parametrize("text, kind", [
    (CONTENT, None),
    ("", "empty"),
    ("Einen Moment noch: Bitte bestätigen Sie, dass kein Programm diese Seite lädt.", "empty"),
    ("Access to this page has been denied.", "check"),
    ("Your IP has been blocked by our security system", "check"),
    ("Robot or human?\nActivate and hold the button", "check"),
    ("Performance and security by Cloudflare", "check"),
    ("Click the button below to continue shopping\nContinue shopping\nConditions of Use", "check"),
    ("Please log in to continue", "login"),
    ("You must be logged in", "login"),
    ("Two-step verification\nEnter the 6-digit code from your app", "login"),
    ("Check your phone. We sent a notification to it.", "login"),
    ("We have texted you a new security code.", "login"),
    ("Verify it’s you", "login"),
    ("502 Bad Gateway nginx", "error"),
    ("This site can’t be reached", "error"),
    ("Oops! 404 - Page not found. Something went wrong.", "missing"),
    ("The page you are looking for doesn't exist", "missing"),
    ("[Home](/)\n# Page Not Found\nOops!\n" + "## Your privacy choices\nWe use cookies. " * 200, "missing"),
    ("# **404**\n" + "All about us. " * 300, "missing"),
    ("# 404 Media\n" + "The latest news. " * 300, None),
    ("# News\n" + "The latest news. " * 300 + "\n# Not found", None),
    ("We can’t seem to find the page you’re looking for. Something went wrong.", "missing"),
    (CONTENT * 10 + "Access denied. Please log in. 404 not found.", None),  # an article that uses the words
    (CONTENT + "Contact us. This site is protected by reCAPTCHA and the Google Privacy Policy applies.", None),
    (CONTENT + "The road was blocked on Monday. Log in | Sign up | Search", None),
    (CONTENT + "The editors sent the authors a list of the code changes.", None),
])
def test_the_text_of_a_page_tells_what_seems_wrong_with_it(text, kind):
    finding = find_in_page(text, "https://example.com/page")
    assert (finding.kind if finding else None) == kind
    assert finding is None or finding.needs_attention == (kind != "missing")


@pytest.mark.parametrize("url, final_url, title, status, text, kind", [
    ("https://example.com/a", "https://example.com/login?next=/a", "", None, "Welcome back", "login"),
    ("https://example.com/login", "https://example.com/login", "", None, CONTENT, None),
    ("https://example.com/a", "https://accounts.example.com/x?next=/a", "", None, "Welcome back", "login"),
    ("https://accounts.example.com/a", "https://accounts.example.com/b", "", None, CONTENT, None),
    ("https://example.com/a", "https://consent.example.com/m?continue=/a", "", None, "Before you continue", "consent"),
    ("https://example.com/a", "https://example.com/users/sign_in", "", None, "Welcome back", "login"),
    ("https://example.com/a", "https://example.com/wp-login.php?redirect_to=/a", "", None, "Welcome back", "login"),
    ("https://example.com/a", "https://example.com/en/session/new", "", None, "Welcome back", "login"),
    ("https://example.com/a", "https://example.com/blog/sign-up-now", "", None, CONTENT, None),
    ("https://example.com/old/page", "https://example.com/", "", None, "Welcome", "missing"),
    ("https://www.example.com/old", "https://example.com", "", None, CONTENT * 10, "missing"),
    ("https://example.com/en-US/Home.aspx", "https://example.com/", "", None, CONTENT, None),
    ("https://example.com/index.html", "https://example.com/", "", None, CONTENT, None),
    ("https://example.com/en", "https://example.com/", "", None, CONTENT, None),
    ("https://example.com/en", "https://example.com/en/", "", None, CONTENT, None),
    ("https://short.example.com/x1", "https://example.com/", "", None, CONTENT, None),
    ("https://example.com/a", "", "Just a moment...", None, "Checking", "check"),
    ("https://example.com/a", "", "", 403, "", "check"),
    ("https://example.com/a", "", "", 404, "Nothing here", "missing"),
    ("https://example.com/chart.png", "", "", None, "", None),  # which has no text either
])
def test_where_a_page_led_to_and_how_it_was_sent_tell_too(url, final_url, title, status, text, kind):
    finding = find_in_page(text, url, final_url, title, status)
    assert (finding.kind if finding else None) == kind
