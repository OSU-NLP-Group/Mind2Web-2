"""Failures of the evaluation environment, which leave an answer unscored instead of lowering its score."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator, List, Optional

from .llm_client.judge import JudgeError

_failures: ContextVar[Optional[List[HarnessError]]] = ContextVar("mind2web2_harness_failures", default=None)


class HarnessError(JudgeError):
    """The evaluation environment failed, so the answer cannot be scored now.

    Raised when the browser cannot be launched, the task's page cache cannot be
    read or written, Google Maps cannot be asked, and for any other error that
    loading a page was not expected to raise.  Such a failure says nothing about
    the answer, so it must not fail a check.  It subclasses :class:`JudgeError`
    so that every handler that lets a judge failure propagate does the same for
    it: the answer is reported as not scored and evaluated again on the next run.

    Eval scripts may catch the error and count it against the answer.  So each
    one is also noted for the evaluation in which it is created: see
    :func:`noted_failures`.
    """

    def __init__(self, message: str):
        super().__init__(message)
        failures = _failures.get()
        if failures is not None:
            failures.append(self)


@contextmanager
def noted_failures() -> Iterator[List[HarnessError]]:
    """The failures that occur in the block and in the tasks started in it, for the evaluation of one answer."""
    failures: List[HarnessError] = []
    token = _failures.set(failures)
    try:
        yield failures
    finally:
        _failures.reset(token)


def raise_noted_failure() -> None:
    """Raise the first failure of the current evaluation, if there is one: more work on the answer would be wasted."""
    if failures := _failures.get():
        raise failures[0]
