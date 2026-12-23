"""Which Python files are accepted as the eval script of a task."""
from __future__ import annotations

import asyncio

import pytest

from mind2web2 import load_eval_script

PARAMETERS = "client, answer, agent_name, answer_name, cache, semaphore, logger, model=None"


def test_a_script_may_postpone_the_annotations_of_its_models(tmp_path):
    script = tmp_path / "task.py"
    script.write_text(f"""
from __future__ import annotations
from pydantic import BaseModel

class Hotel(BaseModel):
    rooms: list[Room]

class Room(BaseModel):
    name: str

async def evaluate_answer({PARAMETERS}):
    return Hotel(rooms=[{{"name": answer}}]).model_dump()
""")
    evaluate_answer = load_eval_script(script)
    arguments = dict.fromkeys(["client", "agent_name", "answer_name", "cache", "semaphore", "logger"])
    assert asyncio.run(evaluate_answer(answer="Blue", **arguments)) == {"rooms": [{"name": "Blue"}]}


@pytest.mark.parametrize("source, error, message", [
    ("x = 1", AttributeError, "does not define evaluate_answer"),
    (f"def evaluate_answer({PARAMETERS}): pass", TypeError, "async def"),
    ("async def evaluate_answer(client, answer, agent_name, answer_name, logger): pass", TypeError, "cache, semaphore"),
])
def test_other_files_are_refused_with_the_reason(tmp_path, source, error, message):
    (tmp_path / "task.py").write_text(source)
    with pytest.raises(error, match=message):
        load_eval_script(tmp_path / "task.py")
    with pytest.raises(FileNotFoundError):
        load_eval_script(tmp_path / "missing.py")
