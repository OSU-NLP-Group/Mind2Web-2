"""Which prefixes of a request are written to the prompt cache, and the order in which requests that share one are sent."""
from __future__ import annotations

import asyncio

import pytest
from pydantic import BaseModel

from mind2web2.llm_client import prompt_cache
from mind2web2.llm_client.prompt_cache import (
    PrefixGate, end_of_prefix, prefix_keys, with_cache_fields, without_cache_fields,
)


class Verdict(BaseModel):
    result: bool


class Facts(BaseModel):
    name: str


def text(content: str) -> dict:
    return {"type": "text", "text": content}


def request(page: str, answer: str, claim: str, **settings) -> dict:
    parts = [end_of_prefix(text(page)), end_of_prefix(text(answer)), text(claim)]
    return {"model": "judge", "response_format": Verdict, "messages": [
        {"role": "system", "content": "The rules"}, {"role": "user", "content": parts}], **settings}


def test_the_keys_name_the_marked_prefixes_and_not_what_follows_them():
    page, answer = prefix_keys(request("page", "answer", "claim"))
    assert prefix_keys(request("page", "answer", "another claim")) == [page, answer]
    other_answer = prefix_keys(request("page", "another answer", "claim"))
    assert other_answer[0] == page and other_answer[1] != answer
    assert not {page, answer} & set(prefix_keys(request("another page", "answer", "claim")))
    assert prefix_keys({"messages": [{"role": "user", "content": "No marks"}]}) == []


@pytest.mark.parametrize("setting", [{"model": "another"}, {"response_format": Facts}, {"reasoning_effort": "high"}])
def test_requests_that_differ_in_what_precedes_the_messages_share_no_prefix(setting):
    assert not set(prefix_keys(request("page", "answer", "claim"))) & set(
        prefix_keys(request("page", "answer", "claim", **setting)))


def test_the_cache_fields_can_be_added_and_removed_without_changing_the_rest():
    original = request("page", "answer", "claim")
    keys = prefix_keys(original)
    sent = with_cache_fields(original, keys)
    assert sent == {**original, "prompt_cache_options": {"mode": "explicit"}, "prompt_cache_key": f"mind2web2-{keys[0]}"}
    assert len(sent["prompt_cache_key"]) <= 64
    assert "prompt_cache_key" not in with_cache_fields({"messages": []}, [])

    plain = without_cache_fields(sent)
    assert plain["messages"][1]["content"] == [text("page"), text("answer"), text("claim")]
    assert plain["messages"][0] == original["messages"][0] and set(plain) == set(original)
    assert "prompt_cache_breakpoint" in original["messages"][1]["content"][0]  # the original is left as it was


# ------------------------------------------------------------------ the gate

class Server:
    """Records when requests start and end; each takes until ``release`` allows it."""

    def __init__(self) -> None:
        self.gate = PrefixGate()
        self.running: list[str] = []
        self.release: dict[str, asyncio.Event] = {}

    async def request(self, name: str, *keys: str, fails: bool = False) -> None:
        self.release[name] = asyncio.Event()
        async with self.gate.turn(keys):
            self.running.append(name)
            await self.release[name].wait()
            self.running.remove(name)
            if fails:
                raise RuntimeError("the request failed")

    async def finish(self, *names: str) -> None:
        for name in names:
            self.release[name].set()
        await settle()


async def settle() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


def test_requests_that_share_a_prefix_wait_for_the_first_and_then_run_together():
    async def main():
        server = Server()
        tasks = [asyncio.create_task(server.request(name, "page")) for name in ("a", "b", "c")]
        tasks += [asyncio.create_task(server.request("other", "other page")),
                  asyncio.create_task(server.request("unmarked"))]
        await settle()
        assert server.running == ["a", "other", "unmarked"]
        await server.finish("a")
        assert sorted(server.running) == ["b", "c", "other", "unmarked"]
        await server.finish("b", "c", "other", "unmarked")
        await asyncio.gather(*tasks)

    asyncio.run(main())


def test_only_the_first_request_with_a_new_answer_writes_it_after_a_page_that_is_cached():
    async def main():
        server = Server()
        tasks = [asyncio.create_task(server.request("first", "page", "page+answer 1"))]
        await settle()
        await server.finish("first")
        tasks += [asyncio.create_task(server.request(name, "page", key)) for name, key in (
            ("a", "page+answer 2"), ("b", "page+answer 2"), ("c", "page+answer 1"), ("d", "page+answer 3"))]
        await settle()
        assert server.running == ["a", "c", "d"]  # b shares its answer with a
        await server.finish("a", "b", "c", "d")
        await asyncio.gather(*tasks)

    asyncio.run(main())


def test_when_the_request_that_writes_a_prefix_fails_the_next_one_writes_it():
    async def main():
        server = Server()
        failing = asyncio.create_task(server.request("a", "page", fails=True))
        others = [asyncio.create_task(server.request(name, "page")) for name in ("b", "c")]
        await settle()
        await server.finish("a")
        assert server.running == ["b"]
        with pytest.raises(RuntimeError):
            await failing
        others[0].cancel()
        await settle()
        assert server.running[-1] == "c"
        await server.finish("c")
        await asyncio.gather(*others, return_exceptions=True)

    asyncio.run(main())


def test_a_prefix_is_written_again_once_it_has_expired(monkeypatch):
    now = 1000.0
    monkeypatch.setattr(prompt_cache.time, "monotonic", lambda: now)

    async def main():
        nonlocal now
        gate = PrefixGate()

        async def concurrent() -> int:
            """How many of two requests with the prefix run at once."""
            running = most = 0

            async def one():
                nonlocal running, most
                async with gate.turn(["page"]):
                    running += 1
                    most = max(most, running)
                    await settle()
                    running -= 1
            await asyncio.gather(one(), one())
            return most

        assert await concurrent() == 1
        assert await concurrent() == 2
        now += prompt_cache.LIFETIME_SECONDS - 1
        assert await concurrent() == 2  # reading it keeps it for another lifetime
        now += prompt_cache.LIFETIME_SECONDS - 1
        assert await concurrent() == 2
        now += prompt_cache.LIFETIME_SECONDS
        assert await concurrent() == 1

    asyncio.run(main())
