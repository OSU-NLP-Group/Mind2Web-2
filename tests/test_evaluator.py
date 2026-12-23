"""The API of eval scripts: which checks are skipped, how sources are interpreted, and what the result contains.

The judge is a scripted fake, and pages come from a cache in a temporary directory.
"""
from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel

from judging import LOGGER, URL, ScriptedJudge, page_cache
from mind2web2 import Evaluator
from mind2web2.llm_client import JudgeError


class Facts(BaseModel):
    name: str


def evaluator_on(tmp_path, *outcomes) -> tuple[Evaluator, ScriptedJudge]:
    judge = ScriptedJudge(*outcomes)
    evaluator = Evaluator()
    evaluator.initialize(task_id="task", agent_name="agent", answer_name="answer_1.md", client=judge,
                         task_description="The task", answer="An answer", global_cache=page_cache(tmp_path),
                         global_semaphore=asyncio.Semaphore(1), logger=LOGGER, default_model="judge-x")
    return evaluator, judge


def failing(claim: str):
    """A judge's outcome: every claim holds except ``claim``."""
    return lambda request: f"<claim>\n{claim}\n</claim>" not in request["messages"][-1]["content"][-1]["text"]


def asked(judge: ScriptedJudge) -> set[str]:
    """The claims that the judge was asked about."""
    return {request["messages"][-1]["content"][-1]["text"].split("\n")[1] for request in judge.requests}


# ------------------------------------------------------------------ skipped checks

def test_a_check_is_skipped_once_a_leaf_it_depends_on_failed(tmp_path):
    ev, judge = evaluator_on(tmp_path, failing("gate"))

    async def main():
        gate = ev.add_leaf("gate", "A critical sibling", critical=True)
        item = ev.add_parallel("item", "An item")
        inner = ev.add_sequential("inner", "Steps", parent=item)
        below = ev.add_leaf("below", "Below a sibling of the gate", parent=inner)
        await ev.verify("gate", gate)
        await ev.verify("below", below, URL)
        return gate, below

    gate, below = asyncio.run(main())
    assert (gate.status, below.status, below.score) == ("failed", "skipped", 0.0)
    assert below.evidence == {"claim": "below", "sources": [URL], "checks": [], "skipped_because": "gate"}
    assert asked(judge) == {"gate"}


def test_the_steps_after_a_failed_step_are_skipped_and_the_earlier_ones_and_other_items_are_not(tmp_path):
    ev, judge = evaluator_on(tmp_path, failing("second"))

    async def main():
        steps = ev.add_sequential("steps", "Steps")
        leaves = [ev.add_leaf(name, name, parent=steps) for name in ("first", "second", "third")]
        other = ev.add_leaf("other", "Another item")  # follows the steps, but its parent is parallel
        for leaf in (leaves[1], leaves[2], leaves[0], other):
            await ev.verify(leaf.id, leaf)
        return [leaf.status for leaf in (*leaves, other)]

    assert asyncio.run(main()) == ["passed", "failed", "skipped", "passed"]
    assert asked(judge) == {"first", "second", "other"}


def test_a_skipped_leaf_and_an_extra_prerequisite_skip_the_checks_that_depend_on_them(tmp_path):
    ev, judge = evaluator_on(tmp_path, failing("a"))

    async def main():
        a, b, c, d = (ev.add_leaf(name, name) for name in "abcd")
        await ev.verify("a", a)
        await ev.verify("b", b, extra_prerequisites=[a])
        await ev.verify("c", c, extra_prerequisites=[b])
        await ev.verify("d", d)
        with pytest.raises(ValueError, match="depend on itself"):
            await ev.verify("d", d, extra_prerequisites=[d])
        return [node.status for node in (a, b, c, d)]

    assert asyncio.run(main()) == ["failed", "skipped", "skipped", "passed"]
    assert asked(judge) == {"a", "d"}


def test_an_unverified_or_passed_prerequisite_skips_nothing(tmp_path):
    ev, judge = evaluator_on(tmp_path, True)

    async def main():
        steps = ev.add_sequential("steps", "Steps", critical=True)
        first, second = (ev.add_leaf(name, name, parent=steps, critical=True) for name in ("first", "second"))
        assert await ev.verify("second", second)  # before the first one has an outcome
        assert await ev.verify("first", first)

    asyncio.run(main())
    assert asked(judge) == {"first", "second"}


# ------------------------------------------------------------------ sources

@pytest.mark.parametrize("sources, checked", [
    (None, [None]), ([], [None]),           # without sources, the claim is judged by itself
    (URL, [URL]), ([URL], [URL]), ((URL,), [URL]),
    ("", [""]), ([None], [""]),             # a source that the answer does not give cannot support the claim
])
def test_the_forms_in_which_scripts_give_sources(tmp_path, sources, checked):
    ev, judge = evaluator_on(tmp_path, True)
    leaf = ev.add_leaf("leaf", "A leaf")
    passed = asyncio.run(ev.verify("claim", leaf, sources))
    assert [check["url"] for check in leaf.evidence["checks"]] == checked
    assert passed == (checked != [""]) == bool(judge.requests)


def test_a_batch_raises_a_judge_failure_after_all_its_checks_have_ended(tmp_path):
    ev, judge = evaluator_on(tmp_path, JudgeError("judge unavailable"))
    a, b = ev.add_leaf("a", "a"), ev.add_leaf("b", "b")

    async def main():
        with pytest.raises(JudgeError):
            await ev.batch_verify([("a", None, a, None), ("b", None, b, None)])
        return len(asyncio.all_tasks())

    assert asyncio.run(main()) == 1  # only this one


# ------------------------------------------------------------------ the result

def test_the_summary_holds_the_score_the_tree_and_what_was_extracted(tmp_path):
    ev, judge = evaluator_on(tmp_path, Facts(name="Ada"), failing("wrong"))

    async def main():
        await ev.extract("Extract the name.", Facts, "facts")
        node = ev.add_parallel("node", "An item")
        for claim in ("right", "wrong"):
            await ev.verify(claim, ev.add_leaf("leaf", claim, parent=node))
        ev.add_custom_node(True, "given", "The answer gives a name", critical=False)
        ev.add_ground_truth({"name": "Ada"})
        ev.add_custom_info({"note": 1}, "note")
        assert ev.score() == 0.75
        return ev.get_summary()

    result = asyncio.run(main())
    assert (result["final_score"], result["judge_model"], result["judge"]) == (0.75, "judge-x", None)
    assert (result["agent_name"], result["answer_name"]) == ("agent", "answer_1.md")
    assert result["judge_usage"]["requests"] == len(judge.requests) == 5
    [breakdown] = result["eval_breakdown"]
    assert breakdown["info"] == [{"facts": {"name": "Ada"}}, {"ground_truth": {"name": "Ada"}}, {"note": {"note": 1}}]
    tree = breakdown["verification_tree"]
    assert [(child["id"], child["score"], child["status"]) for child in tree["children"]] == [
        ("node", 0.5, "partial"), ("given", 1.0, "passed")]
    assert [leaf["id"] for leaf in tree["children"][0]["children"]] == ["leaf", "leaf_1"]  # ids are made unique
    assert result["tree_statistics"] == {"depth": 2, "total_nodes": 5, "leaf_nodes": 3}


def test_an_evaluator_must_be_initialized_first():
    with pytest.raises(ValueError, match="initialize"):
        Evaluator().get_summary()
    with pytest.raises(ValueError, match="initialize"):
        asyncio.run(Evaluator().verify("claim", None))
