"""Loading the eval script of a task."""
from __future__ import annotations

import importlib.util
import inspect
import sys
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Union

_PARAMETERS = {"client", "answer", "agent_name", "answer_name", "cache", "semaphore", "logger"}


def load_eval_script(path: Union[str, Path]) -> Callable[..., Awaitable[Dict[str, Any]]]:
    """The ``evaluate_answer`` coroutine function that the Python file at ``path`` defines.

    Raises ``FileNotFoundError`` if there is no such file, ``AttributeError`` if
    it does not define ``evaluate_answer``, ``TypeError`` if that is not an
    ``async def`` with the parameters that the evaluation passes, and whatever
    running the file raises.
    """
    path = Path(path).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(path)
    name = f"mind2web2_dynamic_{uuid.uuid4().hex}"  # unique, since scripts of different versions share file names
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"{path} is not a Python file")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # pydantic looks up the types of a script's models there
    spec.loader.exec_module(module)

    if not hasattr(module, "evaluate_answer"):
        raise AttributeError(f"{path} does not define evaluate_answer")
    evaluate_answer = module.evaluate_answer
    if not inspect.iscoroutinefunction(evaluate_answer):
        raise TypeError(f"evaluate_answer in {path} must be defined with async def")
    if missing := _PARAMETERS - inspect.signature(evaluate_answer).parameters.keys():
        raise TypeError(f"evaluate_answer in {path} lacks the parameters {', '.join(sorted(missing))}")
    return evaluate_answer
