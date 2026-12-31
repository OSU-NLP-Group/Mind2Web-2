# llm_client: The Judge's LLM Client

Everything that sends a request to the judge goes through `LLMClient`. It is asynchronous only.

## judge.py: Configuration, Errors, Accounting
- `DEFAULT_JUDGE_MODEL = "gpt-6.1-terra"`. To change the default judge, change it here and add its prices to `TOKEN_PRICES`.
- `JudgeConfig(model, reasoning_effort=None, temperature=None)`: a parameter that is `None` is not sent. `describe()` is recorded in every result.
- `JudgeError`: a request failed for good. Let it propagate: the answer is then reported as not scored and evaluated again on the next run, so a judge outage never lowers a score.
- `JudgeContentError(JudgeError)`: the judge rejected what one request contains (a refusal, the content filter, an output cut off, a request longer than its context). Only the check or extraction that sent it fails; the answer is scored.
- `JudgeUsage`: requests, tokens (including those read from and written to the prompt cache), failures, and rejections. Each answer has one (`judge_usage` in its result), and `LLMClient.usage` adds up a whole run.

## prompt_cache.py: Which Parts of a Request Are Cached
Most requests repeat most of their input, so the order of a prompt's parts decides what a run costs. The rules, explained in the module's docstring:
- Put what other requests repeat first, and what only this request asks last. Never put anything that varies (a claim, an id, a time) before the page or the answer.
- Mark the end of a repeated part with `end_of_prefix(part)`. Nothing else is written to the cache, because writing costs 1.25 times the input price.
- Requests that share a marked prefix must also have the same output schema, model, and reasoning effort: these come before the messages in the cached prefix.

`LLMClient` does the rest: it sends the cache parameters, and `PrefixGate` holds back the requests that share a prefix until the first of them has written it. A server that rejects the parameters gets plain requests.

## base_client.py: `LLMClient`
- `LLMClient(provider="openai" | "azure_openai", judge=None, *, base_url=None, max_concurrent_requests=30, retry_seconds=900, ...)`; the environment variables of each provider are in its docstring.
- `await client.async_response(**request)`: a Pydantic `response_format` returns the parsed object, otherwise the message text; `count_token=True` returns `(answer, tokens)`.
- Every request goes to the judge's model with the judge's parameters, whatever the caller passes, so a run never mixes judges.
- Transient errors are retried until `retry_seconds` have passed; everything else raises `JudgeError` or `JudgeContentError` at once. The SDK's own retries are off.
- While the server limits the rate, no request is sent, and then the oldest goes first (`_Line`). If each request waited for itself, small ones would use up the rate as it becomes free, and large ones would never fit in.
- Eval scripts import `LLMClient` from this path, so the file keeps its name.
