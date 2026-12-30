"""LLMClient: judge enforcement, request parameters, prompt caching, retries, and failure reporting.

The OpenAI SDK's ``chat.completions`` object is replaced by a scripted fake, so
no request leaves the process.
"""
from __future__ import annotations

import asyncio
import selectors
import time
from contextlib import closing
from types import SimpleNamespace

import httpx2  # the OpenAI SDK's HTTP library
import openai
import pytest
from pydantic import BaseModel

from mind2web2.llm_client import (
    DEFAULT_JUDGE_MODEL, JudgeConfig, JudgeContentError, JudgeError, JudgeUsage, LLMClient, base_client,
)
from mind2web2.llm_client.prompt_cache import end_of_prefix
from mind2web2.utils.logging_setup import cleanup_logger, close_run_logging, configure_run_logging, create_logger, logging_to

REQUEST = httpx2.Request("POST", "https://api.openai.com/v1/chat/completions")


class Verdict(BaseModel):
    reasoning: str
    result: bool


def status_error(cls, status: int, headers: dict | None = None, code: str | None = None, message: str | None = None):
    response = httpx2.Response(status, request=REQUEST, headers=headers or {})
    return cls(message or f"HTTP {status}", response=response, body={"code": code} if code else None)


def completion(parsed=None, content=None, refusal=None):
    usage = SimpleNamespace(
        prompt_tokens=10, completion_tokens=5,
        prompt_tokens_details=SimpleNamespace(cached_tokens=4, cache_write_tokens=2),
        completion_tokens_details=SimpleNamespace(reasoning_tokens=3),
    )
    message = SimpleNamespace(parsed=parsed, content=content, refusal=refusal)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage, model="snapshot-2026-01-01")


class ScriptedCompletions:
    """Returns (or raises) the given outcomes in order and records every call."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls: list[tuple[str, dict]] = []

    def _next(self, method: str, kwargs: dict):
        self.calls.append((method, kwargs))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def parse(self, **kwargs):
        return self._next("parse", kwargs)

    async def create(self, **kwargs):
        return self._next("create", kwargs)


class SlowCompletions:
    """Takes a moment for every request; ``in_flight`` lists how many were running as each one started."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.running = 0
        self.in_flight: list[int] = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        self.running += 1
        self.in_flight.append(self.running)
        await asyncio.sleep(0.01)
        self.running -= 1
        return completion(content="pong")


def make_client(completions, monkeypatch, judge: JudgeConfig | None = None, **kwargs) -> LLMClient:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    client = LLMClient("openai", judge, retry_initial_delay=0.001, **kwargs)
    client.client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    return client


def ask(client: LLMClient, **request):
    return asyncio.run(client.async_response(**{"messages": MESSAGES, **request}))


def ask_at_once(client: LLMClient, count: int, messages: list[dict]) -> list:
    async def main():
        return await asyncio.gather(*(client.async_response(messages=messages) for _ in range(count)))

    return asyncio.run(main())


@pytest.fixture
def waits(monkeypatch) -> list[float]:
    """Lets the waits between attempts pass at once, and lists them."""
    waited: list[float] = []

    async def sleep(seconds):
        waited.append(seconds)

    monkeypatch.setattr(base_client.asyncio, "sleep", sleep)
    monkeypatch.setattr(base_client, "time", SimpleNamespace(monotonic=lambda: time.monotonic() + sum(waited)))
    return waited


MESSAGES = [{"role": "user", "content": "Is the claim supported?"}]


def test_judge_config_sends_only_the_parameters_that_are_set():
    assert JudgeConfig().request_params() == {"model": DEFAULT_JUDGE_MODEL}
    config = JudgeConfig(model="judge-x", temperature=0.0)
    assert config.request_params() == {"model": "judge-x", "temperature": 0.0}
    assert config.describe() == {"model": "judge-x", "reasoning_effort": None, "temperature": 0.0}


def test_every_request_goes_to_the_judge_model_with_the_judge_parameters(monkeypatch):
    verdict = Verdict(reasoning="ok", result=True)
    completions = ScriptedCompletions(completion(parsed=verdict), completion(content="hello"))
    client = make_client(completions, monkeypatch, JudgeConfig(reasoning_effort="high"))
    result, tokens = ask(client, model="o4-mini", temperature=0.0, response_format=Verdict, count_token=True)
    assert result is verdict
    assert tokens == {"input_tokens": 10, "cached_input_tokens": 4, "cache_write_tokens": 2, "output_tokens": 5,
                      "reasoning_tokens": 3, "served_model": "snapshot-2026-01-01"}
    assert ask(client, model="gpt-4.1") == "hello"

    (method, sent), (plain_method, plain) = completions.calls
    judge = {"model": DEFAULT_JUDGE_MODEL, "reasoning_effort": "high", "messages": MESSAGES,
             "prompt_cache_options": {"mode": "explicit"}, "timeout": base_client.DEFAULT_TIMEOUT_SECONDS}
    assert (method, sent) == ("parse", {**judge, "response_format": Verdict})
    assert (plain_method, plain) == ("create", judge)
    assert client.usage == JudgeUsage(requests=2, input_tokens=20, cached_input_tokens=8, cache_write_tokens=4,
                                      output_tokens=10, reasoning_tokens=6, served_models={"snapshot-2026-01-01": 2})


# ------------------------------------------------------------------ prompt caching

MARKED = [{"role": "user", "content": [end_of_prefix({"type": "text", "text": "A long page"}),
                                       {"type": "text", "text": "Is the claim supported?"}]}]
UNMARKED = [{"role": "user", "content": [{"type": "text", "text": "A long page"},
                                         {"type": "text", "text": "Is the claim supported?"}]}]


def test_requests_that_share_a_marked_prefix_are_sent_after_the_first_with_one_cache_key(monkeypatch):
    completions = SlowCompletions()
    ask_at_once(make_client(completions, monkeypatch), 4, MARKED)
    assert completions.in_flight == [1, 1, 2, 3]  # the first alone, then the others together
    assert all(call["messages"] == MARKED for call in completions.calls)
    [key] = {call["prompt_cache_key"] for call in completions.calls}
    assert key.startswith("mind2web2-")


@pytest.mark.parametrize("error", [
    status_error(openai.BadRequestError, 400, message="Unrecognized request argument supplied: prompt_cache_options"),
    status_error(openai.UnprocessableEntityError, 422, message="extra fields not permitted: prompt_cache_breakpoint"),
])
def test_a_server_that_does_not_know_prompt_caching_gets_plain_requests(monkeypatch, error):
    completions = ScriptedCompletions(error, completion(content="yes"), completion(content="yes"))
    client = make_client(completions, monkeypatch, JudgeConfig(model="judge-x"))
    assert ask(client, messages=MARKED) == ask(client, messages=MARKED) == "yes"
    first, resent, later = (call for _, call in completions.calls)
    assert "prompt_cache_options" in first
    assert resent == later == {"model": "judge-x", "messages": UNMARKED, "timeout": base_client.DEFAULT_TIMEOUT_SECONDS}


def test_at_most_max_concurrent_requests_are_in_flight(monkeypatch):
    completions = SlowCompletions()
    assert ask_at_once(make_client(completions, monkeypatch, max_concurrent_requests=2), 6, MESSAGES) == ["pong"] * 6
    assert max(completions.in_flight) == 2


def test_the_cost_of_a_run_counts_cached_and_written_tokens_at_their_own_prices():
    usage = JudgeUsage(requests=3, input_tokens=1_000_000, cached_input_tokens=700_000, cache_write_tokens=200_000,
                       output_tokens=50_000)
    # 0.1M at $1, 0.7M at $0.05, 0.2M at $1.25, and 0.05M of output at $5
    assert usage.cost("gpt-6.1-terra") == pytest.approx(0.1 + 0.035 + 0.25 + 0.25)
    assert usage.summary("gpt-6.1-terra") == (
        "3 requests, 1,000,000 input tokens (70% read from the prompt cache), 50,000 output tokens; "
        "about $0.64 at gpt-6.1-terra's list prices")
    assert usage.cost("judge-x") is None and "$" not in usage.summary("judge-x")


# ------------------------------------------------------------------ retries

def test_transient_errors_are_retried(monkeypatch):
    verdict = Verdict(reasoning="ok", result=False)
    completions = ScriptedCompletions(
        status_error(openai.RateLimitError, 429, headers={"retry-after-ms": "1"}),
        openai.APIConnectionError(request=REQUEST),
        status_error(openai.InternalServerError, 503),
        completion(parsed=verdict),
    )
    client = make_client(completions, monkeypatch)
    assert ask(client, response_format=Verdict) is verdict
    assert len(completions.calls) == 4


def test_request_timeouts_conflicts_and_retryable_responses_are_retried(monkeypatch):
    """The OpenAI SDK's own rules: 408 and 409 are transient, and ``x-should-retry: true`` overrides the status."""
    verdict = Verdict(reasoning="ok", result=True)
    completions = ScriptedCompletions(
        status_error(openai.APIStatusError, 408),
        status_error(openai.ConflictError, 409),
        status_error(openai.BadRequestError, 400, headers={"x-should-retry": "true"}),
        completion(parsed=verdict),
    )
    client = make_client(completions, monkeypatch)
    assert ask(client, response_format=Verdict) is verdict
    assert len(completions.calls) == 4


def test_a_response_marked_not_retryable_is_not_retried(monkeypatch):
    completions = ScriptedCompletions(
        status_error(openai.InternalServerError, 503, headers={"x-should-retry": "false"}))
    client = make_client(completions, monkeypatch)
    with pytest.raises(JudgeError, match="InternalServerError"):
        ask(client, response_format=Verdict)
    assert len(completions.calls) == 1


@pytest.mark.parametrize("error", [
    status_error(openai.BadRequestError, 400),
    status_error(openai.AuthenticationError, 401),
    status_error(openai.RateLimitError, 429, code="insufficient_quota"),
    status_error(openai.RateLimitError, 429, code="rate_limit_exceeded",
                 message="Request too large for judge-x on tokens per min (TPM): Limit 30000, Requested 45000."),
])
def test_permanent_errors_raise_judge_error_without_retrying(monkeypatch, error):
    completions = ScriptedCompletions(error)
    client = make_client(completions, monkeypatch)
    with pytest.raises(JudgeError, match=type(error).__name__):
        ask(client, response_format=Verdict)
    assert len(completions.calls) == 1


def test_transient_errors_beyond_the_retry_budget_raise_judge_error(monkeypatch):
    completions = ScriptedCompletions(status_error(openai.InternalServerError, 500))
    client = make_client(completions, monkeypatch, retry_seconds=0)
    with pytest.raises(JudgeError, match="InternalServerError"):
        ask(client, response_format=Verdict)


def test_retry_after_is_honored(monkeypatch, waits):
    completions = ScriptedCompletions(
        status_error(openai.RateLimitError, 429, headers={"retry-after": "7"}),
        status_error(openai.RateLimitError, 429, headers={"retry-after-ms": "2500"}),
        completion(content="pong"),
    )
    assert ask(make_client(completions, monkeypatch)) == "pong"
    assert waits == pytest.approx([7.0, 2.5], abs=0.1)  # the backoff alone would wait about a millisecond


class LimitedServer:
    """Accepts 1,000 tokens per second, saves up at most 10,000, and says how long a rejected request has to wait."""

    def __init__(self) -> None:
        self.free, self.last, self.rejected = 10_000.0, 0.0, 0

    async def create(self, tokens: int, **_):
        now = asyncio.get_running_loop().time()
        self.free, self.last = min(10_000.0, self.free + (now - self.last) * 1000), now
        await asyncio.sleep(0.1)
        if tokens > self.free:
            self.rejected += 1
            wait = str(tokens - self.free)
            raise status_error(openai.RateLimitError, 429, headers={"retry-after-ms": wait})
        self.free -= tokens
        await asyncio.sleep(2)
        return completion(content="pong")


class NoWaiting(selectors.DefaultSelector):
    """Lets a loop's timers pass at once, on a clock of its own."""

    now = 0.0

    def select(self, timeout=None):
        self.now += max(0.0, timeout or 0.0)
        return []


def test_a_large_request_gets_its_turn_among_small_ones_at_the_rate_limit(monkeypatch):
    clock, server, took = NoWaiting(), LimitedServer(), {}
    monkeypatch.setattr(base_client, "time", SimpleNamespace(monotonic=lambda: clock.now))
    client = make_client(server, monkeypatch, max_concurrent_requests=10)

    async def send(number: int):
        start = clock.now
        await client.async_response(messages=MESSAGES, tokens=8000 if number == 20 else 1000)
        took[number] = clock.now - start

    async def main():
        numbers = iter(range(300))

        async def one_after_another():
            for number in numbers:
                await send(number)

        await asyncio.gather(*(one_after_another() for _ in range(10)))

    loop = asyncio.SelectorEventLoop(clock)
    loop.time = lambda: clock.now
    with closing(loop):
        loop.run_until_complete(main())
    assert len(took) == 300 and max(took.values()) < 30  # each request by itself takes 2.1 seconds
    assert clock.now < 310  # 307,000 tokens, of which 10,000 were saved up, take 297 seconds


def test_the_run_tells_once_that_the_rate_limit_slows_it_down(tmp_path, monkeypatch, waits):
    limited = status_error(openai.RateLimitError, 429, headers={"retry-after": "1"}, message="Limit 1000000 per minute")
    completions = ScriptedCompletions(limited, limited, completion(content="pong"))
    client = make_client(completions, monkeypatch)
    answer_logger, _ = create_logger("answer_1.md", str(tmp_path / "answer"), enable_console=False)
    run_log = configure_run_logging(tmp_path / "run", "evaluate", console=False)
    try:
        with logging_to(answer_logger):
            assert ask(client) == "pong"
    finally:
        close_run_logging()
        cleanup_logger(answer_logger)
    text = run_log.with_name(f"{run_log.name}.log").read_text(encoding="utf-8")
    assert text.count("The rate limit of the judge slows this run down") == text.count("Limit 1000000 per minute") == 1


def test_each_retry_is_limited_to_the_time_left_in_the_budget(monkeypatch, waits):
    completions = ScriptedCompletions(status_error(openai.InternalServerError, 503), completion(content="pong"))
    assert ask(make_client(completions, monkeypatch, retry_seconds=30)) == "pong"
    (_, first), (_, retry) = completions.calls
    assert first["timeout"] == base_client.DEFAULT_TIMEOUT_SECONDS
    assert 29 < retry["timeout"] <= 30


class Endpoint:
    """A server that refuses connections while ``down`` is true, and for the next ``refusals`` requests."""

    def __init__(self) -> None:
        self.down, self.refusals, self.calls = True, 0, 0

    async def create(self, **kwargs):
        self.calls += 1
        if self.down or self.refusals:
            self.refusals = max(0, self.refusals - 1)
            raise openai.APIConnectionError(request=REQUEST)
        return completion(content="pong")


def test_an_unreachable_server_fails_later_requests_at_their_first_attempt(monkeypatch, waits):
    endpoint = Endpoint()
    client = make_client(endpoint, monkeypatch, retry_seconds=2)
    with pytest.raises(JudgeError, match="APIConnectionError"):
        ask(client)
    assert endpoint.calls > 1  # retried until the budget ran out

    endpoint.calls = 0
    with pytest.raises(JudgeError, match="APIConnectionError"):
        ask(client)
    assert endpoint.calls == 1  # the server is marked unreachable, so no retry

    endpoint.down = False
    assert ask(client) == "pong"  # a success clears the mark
    endpoint.calls, endpoint.refusals = 0, 1
    assert ask(client) == "pong"
    assert endpoint.calls == 2


# ------------------------------------------------------------------ rejections and failures

def test_a_refusal_raises_judge_content_error(monkeypatch):
    completions = ScriptedCompletions(completion(parsed=None, refusal="I can't help with that."))
    client = make_client(completions, monkeypatch)
    with pytest.raises(JudgeContentError, match="refusal: I can't help with that"):
        ask(client, response_format=Verdict)


@pytest.mark.parametrize("error", [
    *(status_error(openai.BadRequestError, 400, code=code) for code in base_client.CONTENT_REJECTION_CODES),
    # what the server answers if it cuts an output off within a structured answer
    status_error(openai.BadRequestError, 400, message="Could not finish the message because max_tokens or model "
                                                      "output limit was reached. Please try again with higher max_tokens."),
    openai.LengthFinishReasonError(completion=completion()),
    openai.ContentFilterFinishReasonError(),
])
def test_rejections_of_a_requests_content_raise_judge_content_error(monkeypatch, error):
    completions = ScriptedCompletions(error)
    client = make_client(completions, monkeypatch)
    with pytest.raises(JudgeError) as raised:
        ask(client, response_format=Verdict)
    assert type(raised.value) is JudgeContentError
    assert len(completions.calls) == 1


@pytest.mark.parametrize("error", [
    status_error(openai.BadRequestError, 400),
    status_error(openai.BadRequestError, 400, code="unsupported_parameter"),
    status_error(openai.AuthenticationError, 401),
    status_error(openai.NotFoundError, 404, code="model_not_found"),
    status_error(openai.RateLimitError, 429, code="insufficient_quota"),
])
def test_failures_of_the_judges_configuration_or_account_are_not_content_rejections(monkeypatch, error):
    completions = ScriptedCompletions(error)
    client = make_client(completions, monkeypatch)
    with pytest.raises(JudgeError) as raised:
        ask(client, response_format=Verdict)
    assert type(raised.value) is JudgeError


@pytest.mark.parametrize("provider, missing", [
    ("openai", "OPENAI_API_KEY"),
    ("azure_openai", "AZURE_OPENAI_ENDPOINT_URL, AZURE_OPENAI_API_VERSION"),
])
def test_missing_environment_variables_are_named(provider, missing, monkeypatch):
    for name in missing.split(", "):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValueError, match=f"not set: {missing}$"):
        LLMClient(provider)


def test_unknown_provider_is_rejected():
    with pytest.raises(ValueError, match="not supported"):
        LLMClient("bedrock_anthropic")


def test_a_base_url_with_azure_openai_is_refused_instead_of_ignored():
    with pytest.raises(ValueError, match="only to the openai provider"):
        LLMClient("azure_openai", base_url="http://localhost:8000/v1")
