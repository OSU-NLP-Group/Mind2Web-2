"""Chat Completions client for OpenAI, Azure OpenAI, and OpenAI-compatible servers."""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
import os
import random
import time
from typing import Any

import openai
import pydantic

from ..utils.logging_setup import logging_to
from .judge import JudgeConfig, JudgeContentError, JudgeError, JudgeUsage
from .prompt_cache import PrefixGate, prefix_keys, with_cache_fields, without_cache_fields

logger = logging.getLogger(__name__)

PROVIDERS = ("openai", "azure_openai")
DEFAULT_MAX_CONCURRENT_REQUESTS = 30
DEFAULT_RETRY_SECONDS = 900.0
DEFAULT_TIMEOUT_SECONDS = 600.0
MAX_RETRY_DELAY_SECONDS = 120.0
MIN_ATTEMPT_SECONDS = 1.0
#: The time between two requests that a rate limit held back: enough for the server to reject the first one.
SPACING_SECONDS = 0.25

_REQUEST_ERRORS = (openai.OpenAIError, pydantic.ValidationError, json.JSONDecodeError)
#: Error codes of HTTP 400 responses that reject a request because of its content.
CONTENT_REJECTION_CODES = ("content_filter", "content_policy_violation", "context_length_exceeded", "invalid_prompt")
#: In the message of the HTTP 400 response, without a code, for an output that was cut off within a structured answer.
OUTPUT_LIMIT_MESSAGE = "output limit was reached"


class LLMClient:
    """Sends judge requests, parsing structured output when ``response_format`` is a Pydantic model.

    ``provider`` is ``"openai"`` or ``"azure_openai"``.  The OpenAI provider reads
    ``OPENAI_API_KEY`` and sends requests to ``base_url``, or to
    ``OPENAI_BASE_URL`` when ``base_url`` is not given, so any OpenAI-compatible
    server (for example a LiteLLM proxy) can serve them.  The Azure provider
    reads ``AZURE_OPENAI_API_KEY``, ``AZURE_OPENAI_ENDPOINT_URL``, and
    ``AZURE_OPENAI_API_VERSION``.

    Every request goes to ``judge.model`` with the judge's parameters, replacing
    any ``model``, ``reasoning_effort``, or ``temperature`` the caller passes.
    At most ``max_concurrent_requests`` are in flight at once.  Only the parts of
    a request that its messages mark are written to the server's prompt cache,
    and requests that share a marked prefix wait for the first of them (see
    :mod:`mind2web2.llm_client.prompt_cache`).  A server that does not accept the
    parameters of prompt caching is sent the requests without them.

    Transient failures are retried with jittered exponential backoff that starts
    at ``retry_initial_delay`` seconds and honors the server's ``retry-after``
    header, until ``retry_seconds`` have passed since the first attempt.  They
    are the failures the OpenAI SDK itself retries: connection errors and
    timeouts, and HTTP 408, 409, 429, and 5xx responses, unless the response's
    ``x-should-retry`` header says otherwise; exhausted quota (HTTP 429 with
    code ``insufficient_quota``) and a request that is larger than the rate limit
    are not retried.  While the server limits the rate (HTTP 429), all requests
    wait, and then the oldest is sent first.  A failure that is not retried, or
    that outlasts the retry budget, raises :class:`JudgeError`.  A rejection
    of the request's content raises its subclass :class:`JudgeContentError`: a
    response without the requested structured output (the error names the
    judge's refusal, if it gave one), an output cut off at the token limit
    (which the server reports as a finish reason, or as HTTP 400 with
    :data:`OUTPUT_LIMIT_MESSAGE` if it cuts within a structured answer), a
    response stopped by the content filter, and HTTP 400 with one of
    :data:`CONTENT_REJECTION_CODES`.

    The first attempt may take up to ``timeout`` seconds, and each retry's
    timeout is cut to the time left in the budget, so a request takes about
    ``max(timeout, retry_seconds)`` in total at most: 15 minutes with the
    defaults (the SDK applies the timeout to each phase of an attempt, such as
    connecting and reading, so one attempt can run somewhat longer).  Once one
    request has spent its whole budget unable to connect to the server (the
    connection is refused or the host name does not resolve; a connection
    attempt that times out counts as a timeout, not as unable to connect), later
    requests that cannot connect fail after their first attempt, until a request
    succeeds again, so that an unreachable endpoint does not hold every request
    for the full budget.

    ``usage`` adds up the successful requests of this client and their tokens.
    """

    def __init__(
            self,
            provider: str = "openai",
            judge: JudgeConfig | None = None,
            *,
            base_url: str | None = None,
            max_concurrent_requests: int = DEFAULT_MAX_CONCURRENT_REQUESTS,
            retry_seconds: float = DEFAULT_RETRY_SECONDS,
            retry_initial_delay: float = 1.0,
            timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        if provider not in PROVIDERS:
            raise ValueError(f"Provider {provider!r} not supported; choose one of {PROVIDERS}")
        self.provider = provider
        self.judge = judge or JudgeConfig()
        self.usage = JudgeUsage()
        self.retry_seconds = retry_seconds
        self.retry_initial_delay = retry_initial_delay
        self.timeout = timeout
        self.client = _sdk_client(provider, base_url)
        self._slots = asyncio.Semaphore(max_concurrent_requests)
        self._prefixes = PrefixGate()
        self._line = _Line()
        self._accepts_cache_fields = True  # until the server rejects them
        self._unreachable = False  # a request spent its whole retry budget unable to connect
        self._rate_limited = False  # the server has rejected a request because of the rate limit

    async def async_response(self, count_token: bool = False, **kwargs: Any) -> Any:
        """Send one request, given as Chat Completions parameters, and return its answer.

        That is the parsed object when ``response_format`` is a Pydantic model,
        else the message text.  With ``count_token``, returns ``(answer,
        tokens)``, where ``tokens`` has the request's ``input_tokens``,
        ``cached_input_tokens``, ``cache_write_tokens``, ``output_tokens``,
        ``reasoning_tokens``, and ``served_model`` (the model the server reports
        serving the request, when it reports one).
        """
        request = {name: value for name, value in kwargs.items() if name not in JudgeConfig.__dataclass_fields__}
        request.update(self.judge.request_params())
        prefixes = prefix_keys(request)
        request = with_cache_fields(request, prefixes) if self._accepts_cache_fields else without_cache_fields(request)
        response_format = request.get("response_format")
        structured = isinstance(response_format, type) and issubclass(response_format, pydantic.BaseModel)
        async with self._prefixes.turn(prefixes), self._slots:
            completion = await self._send(request, structured)
        tokens = _token_counts(completion)
        self.usage.record(tokens)
        answer = _answer(completion, self.judge.model, structured)
        return (answer, tokens) if count_token else answer

    async def _send(self, request: dict[str, Any], structured: bool) -> Any:
        """The server's completion of ``request``, after as many attempts as the retry budget allows."""
        completions = self.client.chat.completions
        call = completions.parse if structured else completions.create
        budget = _RetryBudget(self.retry_seconds, self.retry_initial_delay)
        number = self._line.join()
        await self._line.turn(number)
        timeout = self.timeout
        while True:
            try:
                completion = await call(**request, timeout=timeout)
                self._unreachable = False
                return completion
            except _REQUEST_ERRORS as exc:
                if "prompt_cache_options" in request and _rejects_cache_fields(exc):
                    if self._accepts_cache_fields:
                        self._accepts_cache_fields = False
                        logger.warning("The server does not accept the parameters of prompt caching, "
                                       "so requests are sent without them: %s", exc)
                    request = without_cache_fields(request)
                    continue
                wait = self._next_wait(budget, exc)
                if wait is None:
                    raise _failure(self.judge.model, exc) from exc
                logger.warning("Retrying request to %s in %.1fs after %s: %s",
                               self.judge.model, wait, type(exc).__name__, exc)
                if isinstance(exc, openai.RateLimitError):
                    self._line.hold(wait)
                    self._tell_of_rate_limit(exc)
                else:
                    await asyncio.sleep(wait)
                await self._line.turn(number)
                timeout = budget.attempt_timeout(self.timeout)
                if timeout is None:
                    raise _failure(self.judge.model, exc) from exc

    def _tell_of_rate_limit(self, exc: openai.RateLimitError) -> None:
        """Say once in the run's log, not only in those of the answers, why the run takes longer."""
        if not self._rate_limited:
            self._rate_limited = True
            with logging_to(None):
                logger.warning("The rate limit of the judge slows this run down. Its requests wait and are sent again: "
                               "%s", exc)

    def _next_wait(self, budget: _RetryBudget, exc: BaseException) -> float | None:
        """Seconds to wait before retrying after ``exc``, or ``None`` to give up.

        A failure to connect (not a timeout) gives up at once while the server
        is marked unreachable, and marks it so when it exhausts the budget.
        """
        cannot_connect = isinstance(exc, openai.APIConnectionError) and not isinstance(exc, openai.APITimeoutError)
        if cannot_connect and self._unreachable:
            return None
        wait = budget.next_wait(exc)
        if wait is None and cannot_connect:
            self._unreachable = True
            logger.error("The server could not be reached for the whole retry budget; later requests that "
                         "cannot connect fail without retrying until a request succeeds")
        return wait


class _Line:
    """Holds the requests back while the server limits their rate, and then lets the oldest go first.

    A server that rejects a request says how long it takes until this request
    fits into the limit.  Until then no other request may be sent either: small
    ones would use up the rate as soon as it becomes free, and a large one would
    be rejected until its retry budget ran out.
    """

    def __init__(self) -> None:
        self._numbers = itertools.count()
        self._waiting: set[int] = set()
        self._until = 0.0

    def join(self) -> int:
        """The place of a new request in the line."""
        return next(self._numbers)

    def hold(self, seconds: float) -> None:
        """Send nothing for ``seconds``."""
        self._until = max(self._until, time.monotonic() + seconds)

    async def turn(self, number: int) -> None:
        """Wait until the request with this place in the line may be sent."""
        self._waiting.add(number)
        try:
            while (wait := self._until - time.monotonic()) > 0:
                ahead = sum(other < number for other in self._waiting)
                await asyncio.sleep(wait + ahead * SPACING_SECONDS)
        finally:
            self._waiting.remove(number)


class _RetryBudget:
    """Wait times and timeouts for retrying one request, within a total time budget."""

    def __init__(self, seconds: float, initial_delay: float) -> None:
        self.deadline = time.monotonic() + seconds
        self.delay = initial_delay

    def next_wait(self, exc: BaseException) -> float | None:
        """Seconds to wait before retrying after ``exc``, or ``None`` to give up.

        Gives up when ``exc`` is not transient, and when less than
        ``MIN_ATTEMPT_SECONDS`` of the budget would be left for the retry.
        """
        if not _is_transient(exc):
            return None
        wait = max(self.delay * (0.5 + random.random()), _retry_after(exc) or 0.0)
        wait = min(wait, MAX_RETRY_DELAY_SECONDS)
        if time.monotonic() + wait + MIN_ATTEMPT_SECONDS > self.deadline:
            return None
        self.delay = min(self.delay * 2, MAX_RETRY_DELAY_SECONDS)
        return wait

    def attempt_timeout(self, timeout: float) -> float | None:
        """The timeout of a retry: ``timeout``, cut to the time left in the budget, or ``None`` if too little is left."""
        left = self.deadline - time.monotonic()
        return min(timeout, left) if left >= MIN_ATTEMPT_SECONDS else None


def _is_transient(exc: BaseException) -> bool:
    """Whether a failed request may succeed if sent again.

    Connection errors and timeouts always may.  For an HTTP error response,
    an ``x-should-retry`` header of ``true`` or ``false`` decides; without it,
    408, 409, 429, and 5xx responses may.  Exhausted quota (a 429 with code
    ``insufficient_quota``), a request that is larger than the rate limit (a 429
    that only its message tells from the others), and every other failure may not.
    """
    if isinstance(exc, openai.APIConnectionError):  # includes APITimeoutError
        return True
    if not isinstance(exc, openai.APIStatusError) or exc.code == "insufficient_quota" or "Request too large" in str(exc):
        return False
    should_retry = exc.response.headers.get("x-should-retry")
    if should_retry in ("true", "false"):
        return should_retry == "true"
    return exc.status_code in (408, 409, 429) or exc.status_code >= 500


def _retry_after(exc: BaseException) -> float | None:
    response = getattr(exc, "response", None)
    if response is None:
        return None
    headers = response.headers
    try:
        if "retry-after-ms" in headers:
            return float(headers["retry-after-ms"]) / 1000
        if "retry-after" in headers:
            return float(headers["retry-after"])
    except ValueError:
        return None
    return None


def _sdk_client(provider: str, base_url: str | None) -> openai.AsyncOpenAI:
    # The SDK's own retries are disabled: LLMClient retries within its time budget instead.
    if provider == "openai":
        _require_variables("OPENAI_API_KEY")
        return openai.AsyncOpenAI(base_url=base_url, max_retries=0)
    if base_url is not None:
        raise ValueError("A base URL applies only to the openai provider; Azure OpenAI takes its endpoint from "
                         "AZURE_OPENAI_ENDPOINT_URL")
    _require_variables("AZURE_OPENAI_ENDPOINT_URL", "AZURE_OPENAI_API_VERSION")
    return openai.AsyncAzureOpenAI(
        api_key=os.getenv("AZURE_OPENAI_API_KEY"),
        azure_endpoint=os.getenv("AZURE_OPENAI_ENDPOINT_URL"),
        api_version=os.getenv("AZURE_OPENAI_API_VERSION"),
        max_retries=0,
    )


def _require_variables(*names: str) -> None:
    if missing := [name for name in names if not os.getenv(name)]:
        raise ValueError(f"environment variable not set: {', '.join(missing)}")


def _rejects_cache_fields(exc: BaseException) -> bool:
    """Whether ``exc`` is a server's refusal of a request because of the parameters of prompt caching."""
    return (isinstance(exc, openai.APIStatusError) and exc.status_code in (400, 422)
            and "prompt_cache" in f"{exc} {exc.body}")


def _failure(model: str, exc: BaseException) -> JudgeError:
    """The error for a request that failed for good with ``exc``, of the class its cause calls for."""
    rejected = (isinstance(exc, (openai.LengthFinishReasonError, openai.ContentFilterFinishReasonError))
                or isinstance(exc, openai.APIStatusError) and exc.status_code == 400
                and (exc.code in CONTENT_REJECTION_CODES or OUTPUT_LIMIT_MESSAGE in str(exc)))
    return (JudgeContentError if rejected else JudgeError)(
        f"Request to {model} failed: {type(exc).__name__}: {exc}")


def _answer(completion: Any, model: str, structured: bool) -> Any:
    """What the model answered: the parsed object, or the message text."""
    if not completion.choices:
        raise JudgeError(f"{model} returned no choices")
    message = completion.choices[0].message
    if not structured:
        return message.content
    if message.parsed is None:
        refusal = getattr(message, "refusal", None)
        raise JudgeContentError(f"{model} returned no structured output"
                                + (f" (refusal: {refusal})" if refusal else ""))
    return message.parsed


def _token_counts(completion: Any) -> dict[str, Any]:
    """The token counts of a completion, with 0 for the counts the server omits, and the model that served it, if named."""
    tokens: dict[str, Any] = {}
    if usage := completion.usage:  # some OpenAI-compatible servers omit it
        prompt_details = getattr(usage, "prompt_tokens_details", None)
        completion_details = getattr(usage, "completion_tokens_details", None)
        tokens = {
            "input_tokens": usage.prompt_tokens or 0,
            "cached_input_tokens": getattr(prompt_details, "cached_tokens", None) or 0,
            "cache_write_tokens": getattr(prompt_details, "cache_write_tokens", None) or 0,
            "output_tokens": usage.completion_tokens or 0,
            "reasoning_tokens": getattr(completion_details, "reasoning_tokens", None) or 0,
        }
    if served_model := getattr(completion, "model", None):
        tokens["served_model"] = served_model
    return tokens
