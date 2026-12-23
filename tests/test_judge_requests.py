"""What a judge request contains, which requests a check sends, and what happens when the judge rejects one.

Pages come from a ``CacheFileSys`` in a temporary directory; the judge is a
scripted fake, so no request leaves the process.
"""
from __future__ import annotations

import asyncio
import json

import pytest
from pydantic import BaseModel

from judging import URL, ScriptedJudge, on_judge, page_cache, png
from mind2web2.config import EvaluatorConfig
from mind2web2.eval_toolkit import BinaryEvalResult, Extractor, Verifier, empty_extraction
from mind2web2.llm_client import JudgeContentError, JudgeError
from mind2web2.llm_client.prompt_cache import prefix_keys
from mind2web2.metrics import collect_records, compute_metrics, format_report
from mind2web2.submission import TaskInfo

from test_judge_failures import JudgedClient, evaluate, saved_results, toy_script


class Facts(BaseModel):
    name: str
    year: int | None = None


def verify(verifier: Verifier, claim: str = "claim", *urls: str, **options) -> bool:
    return any(check["passed"] for check in asyncio.run(verifier.verify(claim, urls, **options)))


def texts(parts: list[dict]) -> str:
    return "\n".join(part.get("text", "[image]") for part in parts)


# ------------------------------------------------------------------ the layout of a request

def test_a_check_against_a_page_puts_what_other_checks_repeat_first(tmp_path):
    judge = ScriptedJudge(True)
    cache = page_cache(tmp_path, screenshot=png(1000, 3000))
    verifier = on_judge(Verifier, judge, cache, answer="An answer")
    assert verify(verifier, "It is red.", URL, additional_instruction="Look at the image.")

    parts = judge.parts()
    assert texts(parts) == f"""<task>
task
</task>

<webpage_url>
{URL}
</webpage_url>

<webpage_text>
Page text
</webpage_text>

Images of the rendered webpage follow, from top to bottom. An image taller than 2000 pixels is split into consecutive parts, each overlapping the previous one by 100 pixels.
[image]
[image]
<answer>
An answer
</answer>
<claim>
It is red.
</claim>

<additional_instructions>
Look at the image.
</additional_instructions>"""
    assert ["prompt_cache_breakpoint" in part for part in parts] == [False, False, True, True, False]


def test_checks_of_one_page_share_a_prefix_across_claims_and_answers(tmp_path):
    judge = ScriptedJudge(True)
    cache = page_cache(tmp_path)
    first, second = (on_judge(Verifier, judge, cache, answer=answer) for answer in ("Answer 1", "Answer 2"))
    verify(first, "claim A", URL)
    verify(first, "claim B", URL, additional_instruction="Be lenient.")
    verify(second, "claim A", URL)
    page_a, answer_a = prefix_keys(judge.requests[0])
    page_b, answer_b = prefix_keys(judge.requests[2])
    page_c, answer_c = prefix_keys(judge.requests[4])
    assert page_a == page_b == page_c
    assert answer_a == answer_b != answer_c


def test_checks_without_sources_share_the_task_and_the_answer(tmp_path):
    judge = ScriptedJudge(True)
    verifier = on_judge(Verifier, judge, page_cache(tmp_path))
    verify(verifier, "claim A")
    verify(verifier, "claim B")
    assert texts(judge.parts()) == "<task>\ntask\n</task>\n\n<answer>\nanswer\n</answer>\n<claim>\nclaim B\n</claim>"
    [key_a], [key_b] = prefix_keys(judge.requests[0]), prefix_keys(judge.requests[-1])
    assert key_a == key_b


@pytest.mark.parametrize("instruction", [None, "", "None"])  # scripts write a missing one in all three ways
def test_a_missing_additional_instruction_is_left_out(tmp_path, instruction):
    judge = ScriptedJudge(True)
    verify(on_judge(Verifier, judge, page_cache(tmp_path)), "claim", additional_instruction=instruction)
    assert "additional_instructions" not in texts(judge.parts())


def test_without_the_screenshot_the_request_is_text_and_does_not_mention_images(tmp_path):
    judge = ScriptedJudge(True)
    verify(on_judge(Verifier, judge, page_cache(tmp_path)), "claim", URL, use_screenshot=False)
    assert [part["type"] for part in judge.parts()] == ["text"] * 3
    assert "image" not in texts(judge.parts()).lower()
    assert len(prefix_keys(judge.requests[0])) == 2


@pytest.mark.parametrize("url", [None, URL])
def test_an_extraction_ends_with_its_instruction_and_marks_nothing_for_the_cache(tmp_path, url):
    facts = Facts(name="A", year=1999)
    judge = ScriptedJudge(facts)
    extractor = on_judge(Extractor, judge, page_cache(tmp_path))
    assert asyncio.run(extractor.extract("Extract the name.", Facts, url, additional_instruction="In English.")) == facts
    assert judge.parts()[-1]["text"] == ("<extraction_instruction>\nExtract the name.\n</extraction_instruction>\n\n"
                                         "<additional_instructions>\nIn English.\n</additional_instructions>")
    assert ("<answer>" in texts(judge.parts())) == (url is None)
    assert prefix_keys(judge.requests[0]) == []


# ------------------------------------------------------------------ votes

@pytest.mark.parametrize("votes, passed, requests", [
    ([True, True], True, 2), ([False, False], False, 2), ([True, False, True], True, 3), ([True, False, False], False, 3),
])
def test_votes_are_requested_until_one_side_has_the_majority(tmp_path, votes, passed, requests):
    judge = ScriptedJudge(*votes)
    [check] = asyncio.run(on_judge(Verifier, judge, page_cache(tmp_path)).verify("claim", [URL]))
    assert (check["passed"], check["votes"], len(judge.requests)) == (passed, votes, requests)
    assert check["reasoning"] == f"scripted {passed}"  # a vote of the winning side


def test_the_number_of_votes_can_be_configured_and_must_be_odd(tmp_path):
    judge = ScriptedJudge(True)
    config = EvaluatorConfig(votes=1)
    assert verify(on_judge(Verifier, judge, page_cache(tmp_path), config=config), "claim", URL)
    assert len(judge.requests) == 1
    with pytest.raises(ValueError, match="odd"):
        EvaluatorConfig(votes=2)


# ------------------------------------------------------------------ which sources are checked

def supports(*supporting: str):
    """A judge's outcome: whether the request is about one of the pages ``supporting``."""
    return lambda request: any(f"<webpage_url>\n{url}\n" in request["messages"][-1]["content"][0]["text"]
                               for url in supporting)


def sources(count: int) -> list[str]:
    return [f"https://example.com/{number}" for number in range(count)]


def checked(verifier: Verifier, claim: str, urls: list[str]) -> list[tuple[str, bool]]:
    """Each page checked for ``claim``, in order, and whether it supports the claim."""
    return [(check["url"].rsplit("/", 1)[-1], check["passed"]) for check in asyncio.run(verifier.verify(claim, urls))]


def test_sources_are_checked_until_one_supports_the_claim(tmp_path):
    urls = sources(9)
    cache = page_cache(tmp_path, *urls)
    verifier = on_judge(Verifier, ScriptedJudge(supports(urls[2])), cache)
    assert checked(verifier, "claim", urls) == [("0", False), ("1", False), ("2", True)]  # one page, then two at once

    verifier = on_judge(Verifier, ScriptedJudge(False), cache)
    assert checked(verifier, "claim", urls) == [(str(number), False) for number in range(9)]


def test_a_page_named_by_several_sources_is_checked_once(tmp_path):
    judge = ScriptedJudge(False)
    verifier = on_judge(Verifier, judge, page_cache(tmp_path, "https://example.com/0", "https://example.com/1"))
    checks = asyncio.run(verifier.verify("claim", [
        "https://example.com/0", "http://www.example.com/0/", "https://example.com/0?utm_source=x#top",
        "https://example.com/1"]))
    assert [check["url"] for check in checks] == ["https://example.com/0", "https://example.com/1"]


def test_a_page_that_supported_an_earlier_claim_is_checked_first(tmp_path):
    urls = sources(4)
    judge = ScriptedJudge(supports(urls[2]))
    verifier = on_judge(Verifier, judge, page_cache(tmp_path, *urls))
    assert verify(verifier, "claim A", *urls)
    assert checked(verifier, "claim B", urls) == [("2", True)]

    # A claim that it does not support is checked against the pages judged before, then against the others
    judge.outcomes = [False]
    assert [name for name, _ in checked(verifier, "claim C", urls)] == ["2", "0", "1", "3"]


def test_an_unavailable_source_fails_without_a_request(tmp_path):
    judge = ScriptedJudge(True)
    cache = page_cache(tmp_path)
    cache.record_failure("https://example.com/gone", "HTTP 404")
    checks = asyncio.run(on_judge(Verifier, judge, cache).verify("claim", ["", "https://example.com/gone"]))
    assert [(check["url"], check["passed"], check["note"]) for check in checks] == [
        ("", False, "the page is unavailable"), ("https://example.com/gone", False, "the page is unavailable")]
    assert judge.requests == []


# ------------------------------------------------------------------ rejected requests and errors

def test_a_rejected_request_is_a_failed_vote_and_is_recorded(tmp_path):
    judge = ScriptedJudge(JudgeContentError("refused"), True, True)
    verifier = on_judge(Verifier, judge, page_cache(tmp_path))
    assert verify(verifier, "claim", URL)  # by two votes of three
    [rejection] = verifier.usage.rejections
    assert (rejection["url"], rejection["reason"]) == (URL, "refused")

    judge.outcomes = [JudgeContentError("refused")]
    assert not verify(verifier, "claim", URL)
    assert len(verifier.usage.rejections) == 3  # two more failed votes decide
    assert verifier.usage.failed_requests == 0  # so later requests of the answer are still sent


def test_a_rejected_extraction_gives_empty_values_and_is_recorded(tmp_path):
    extractor = on_judge(Extractor, ScriptedJudge(JudgeContentError("filtered")), page_cache(tmp_path))
    assert asyncio.run(extractor.extract("Extract the facts.", Facts, URL)) == empty_extraction(Facts)
    assert asyncio.run(extractor.extract("Extract the facts.", Facts)) == empty_extraction(Facts)
    assert [(r["url"], r["reason"]) for r in extractor.usage.rejections] == [(URL, "filtered"), (None, "filtered")]
    assert extractor.usage.failed_requests == 0


def test_an_unexpected_error_is_raised_and_ends_the_answers_requests(tmp_path):
    judge = ScriptedJudge(RuntimeError("a bug"), True)
    verifier = on_judge(Verifier, judge, page_cache(tmp_path))
    with pytest.raises(RuntimeError, match="a bug"):
        verify(verifier, "claim", URL)
    sent = len(judge.requests)
    with pytest.raises(JudgeError, match="RuntimeError: a bug"):  # so a script that catches the first cannot go on
        verify(verifier, "claim", URL)
    assert len(judge.requests) == sent


class RejectingJudgeClient(JudgedClient):
    """A judge that rejects every verification request and answers the others."""

    async def async_response(self, count_token: bool = False, **kwargs):
        if kwargs.get("response_format") is BinaryEvalResult:
            self.calls += 1
            raise JudgeContentError("the request was flagged by the content filter")
        return await super().async_response(count_token=count_token, **kwargs)


def test_an_answer_with_rejected_requests_is_scored_and_listed_in_the_metrics(tmp_path, monkeypatch):
    evaluated, results_root = evaluate(tmp_path, monkeypatch, RejectingJudgeClient(),
                                       toy_script(None, swallow_errors=False))
    [saved] = saved_results(results_root)
    result = json.loads(saved.read_text())
    assert result["final_score"] == evaluated[0]["final_score"] == 0.0
    assert result["judge_usage"]["failed_requests"] == 0
    assert [r["reason"] for r in result["judge_usage"]["rejections"]] == [
        "the request was flagged by the content filter"] * 2  # two failed votes of three

    records, runs = collect_records("agent", ["toy"], tmp_path / "answers", results_root)
    metrics = compute_metrics(records, [TaskInfo("toy", "A")], runs)
    assert metrics["rejected_requests"] == [{"task_id": "toy", "run": 1, "requests": 2}]
    assert metrics["missing_results"] == []
    assert "toy run 1: 2 requests" in format_report(metrics)
