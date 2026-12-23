"""The judge: which model scores answers, how its requests are parameterized, and how they are accounted.

One judge scores every answer of an evaluation run.  :class:`JudgeConfig` names
the model and its request parameters; :class:`~mind2web2.llm_client.LLMClient`
sends every request to that model, whatever model an eval script names, so a
run never mixes judges.  :class:`JudgeUsage` accumulates requests and their
tokens.  :class:`JudgeError` marks a request that failed for good, and its
subclass :class:`JudgeContentError` a request that the judge rejected because
of what it contains.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

DEFAULT_JUDGE_MODEL = "gpt-6.1-terra"


@dataclass(frozen=True)
class TokenPrices:
    """US dollars per million tokens."""

    input: float
    cached_input: float
    cache_write: float
    output: float


#: OpenAI's list prices for requests of at most 272K input tokens (December 2026), used only to
#: estimate what a run cost.  The cost of a judge that is not listed here is not estimated.
TOKEN_PRICES = {
    "gpt-6.1-terra": TokenPrices(input=1.00, cached_input=0.05, cache_write=1.25, output=5.00),
}


@dataclass(frozen=True)
class JudgeConfig:
    """The judge model and the request parameters it is called with.

    ``reasoning_effort`` and ``temperature`` are sent only when set; ``None``
    keeps the model's own default (``"medium"`` for the default judge).
    Reasoning models such as ``gpt-6.1-terra`` accept ``reasoning_effort`` and
    reject ``temperature``; for other models it is the other way around.
    """

    model: str = DEFAULT_JUDGE_MODEL
    reasoning_effort: str | None = None
    temperature: float | None = None

    def request_params(self) -> dict[str, Any]:
        """The Chat Completions parameters that select and configure the judge."""
        return {name: value for name, value in asdict(self).items() if value is not None}

    def describe(self) -> dict[str, Any]:
        """JSON-serializable form, recorded in every evaluation result."""
        return asdict(self)


class JudgeError(RuntimeError):
    """A judge request failed for good, so the answer it was made for cannot be scored.

    Raised after transient failures (connection errors, timeouts, rate limits,
    server errors, and other responses marked as retryable) have been retried
    until the client's retry budget ran out, and immediately for any other
    failure of the judge's availability or configuration: invalid request,
    authentication, unknown model, exhausted quota.  Evaluation code lets it
    propagate instead of scoring the verification as failed, so that a judge
    outage or a configuration mistake never lowers an agent's score.  The
    answer is left without a result and is evaluated again on the next run.

    The subclass :class:`JudgeContentError` is the exception: it is caused by
    one request's content, recurs whenever that request is sent, and is
    confined to the check that made the request.
    """


class JudgeContentError(JudgeError):
    """The judge rejected one request because of its content, so resending it would fail again.

    Raised for a content-filter or usage-policy rejection (HTTP 400 with code
    ``content_filter``, ``content_policy_violation``, or ``invalid_prompt``, or
    a response that stopped at the content filter), a request longer than the
    model's context (``context_length_exceeded``), an output cut off at the
    token limit, and a response without the requested structured output, which
    includes a refusal to answer a structured request.  Evaluation scores the
    check that made the request as failed (a failed vote under majority voting,
    empty values for an extraction), records the rejection in the answer's
    :class:`JudgeUsage`, and scores the answer as usual; the metrics list the
    answers with rejected requests.  It does not count as a failed request, so
    the answer's later requests are still sent.
    """


@dataclass
class JudgeUsage:
    """Judge requests and their tokens: those made for one answer, or all those a client sent.

    ``input_tokens`` includes ``cached_input_tokens``, which were read from the
    prompt cache, and ``cache_write_tokens``, which were written to it (see
    :mod:`mind2web2.llm_client.prompt_cache`); ``output_tokens`` includes
    ``reasoning_tokens``.

    ``served_models`` counts the successful requests per model name that the
    server reported in its responses.  It can differ from the configured
    model: an alias can name a dated snapshot, an Azure deployment name can
    point at any model, and a server behind ``--judge-base-url`` may map
    names.  Servers that report no model are not counted.

    The remaining fields are used for one answer.  ``rejections`` lists the
    requests the judge rejected because of their content
    (:class:`JudgeContentError`), each as ``{"check", "url", "reason"}``: the
    operation that made the request, the page it contained (``None`` for a
    request without one), and the error message; they are not in ``requests``
    or ``failed_requests``.  ``harness_failures`` counts the page loads that
    failed because of the evaluation environment
    (:class:`mind2web2.pages.HarnessError`), not because of the answer; like
    ``failed_requests``, any of them leaves the answer unscored.
    """

    requests: int = 0
    input_tokens: int = 0
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    served_models: dict[str, int] = field(default_factory=dict)
    failed_requests: int = 0
    first_failure: str | None = None  # "<error type>: <message>" of the first failed request; not in as_dict()
    rejections: list[dict[str, Any]] = field(default_factory=list)
    harness_failures: int = 0

    def record(self, tokens: dict[str, Any]) -> None:
        """Add one successful request with the token counts and served model returned by the client."""
        self.requests += 1
        for name in ("input_tokens", "cached_input_tokens", "cache_write_tokens", "output_tokens", "reasoning_tokens"):
            setattr(self, name, getattr(self, name) + tokens.get(name, 0))
        served_model = tokens.get("served_model")
        if served_model:
            self.served_models[served_model] = self.served_models.get(served_model, 0) + 1

    def record_failure(self, error: Exception) -> None:
        """Add one request that failed for good."""
        self.failed_requests += 1
        if self.first_failure is None:
            self.first_failure = f"{type(error).__name__}: {error}"

    def record_rejection(self, check: str, url: str | None, error: JudgeContentError) -> None:
        """Add one request that the judge rejected because of its content."""
        self.rejections.append({"check": check, "url": url, "reason": str(error)})

    def as_dict(self) -> dict[str, Any]:
        """The usage as saved in a result, without ``first_failure``: a result is saved only when no request failed."""
        data = asdict(self)
        del data["first_failure"]
        return data

    def cost(self, model: str) -> float | None:
        """The requests' cost in US dollars at ``model``'s list prices, or ``None`` if they are not in :data:`TOKEN_PRICES`."""
        prices = TOKEN_PRICES.get(model)
        if prices is None:
            return None
        uncached = self.input_tokens - self.cached_input_tokens - self.cache_write_tokens
        return (uncached * prices.input + self.cached_input_tokens * prices.cached_input
                + self.cache_write_tokens * prices.cache_write + self.output_tokens * prices.output) / 1e6

    def summary(self, model: str) -> str:
        """One line for a person: the requests, their tokens, the share read from the prompt cache, and the cost."""
        cached = f" ({self.cached_input_tokens / self.input_tokens:.0%} read from the prompt cache)" \
            if self.input_tokens else ""
        cost = self.cost(model)
        priced = f"; about ${cost:,.2f} at {model}'s list prices" if cost is not None else ""
        return (f"{self.requests:,} requests, {self.input_tokens:,} input tokens{cached}, "
                f"{self.output_tokens:,} output tokens{priced}")
