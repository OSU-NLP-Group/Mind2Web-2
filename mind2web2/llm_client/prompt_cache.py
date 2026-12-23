"""Prompt caching: which part of a request the server keeps, and when requests that share it are sent.

Most judge requests repeat most of their input: several claims are checked
against one page, each by several votes, and a page is 10 to 100 times longer
than a claim.  OpenAI's models from GPT-5.6 on read a repeated prefix from the
prompt cache at a fraction of the input price (a twentieth for
``gpt-6.1-terra``), but charge 1.25 times the input price for writing one, and
by default they write the whole request, up to its last message.  Two requests
that differ in their last lines then share nothing, and each pays for a write
that no one reads.

So a request says itself what to keep.  The code that builds a prompt puts the
content that later requests repeat first and marks the end of it with
:func:`end_of_prefix`; the client writes up to those marks and nothing else, so
a request without marks costs its plain input price.  A prefix can be read only
once the request that writes it has finished, so :class:`PrefixGate` holds back
the requests that share a prefix until the first of them is done.

https://developers.openai.com/api/docs/guides/prompt-caching
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Sequence

#: How long the server keeps a prefix after the request that last wrote or read it.
LIFETIME_SECONDS = 30 * 60.0

_BREAKPOINT = "prompt_cache_breakpoint"


def end_of_prefix(part: dict[str, Any]) -> dict[str, Any]:
    """``part``, a content part of a message, marked as the last one of a prefix that later requests repeat.

    A request may mark up to four prefixes, each containing the one before.
    """
    return {**part, _BREAKPOINT: {"mode": "explicit"}}


def prefix_keys(request: dict[str, Any]) -> list[str]:
    """A digest of each marked prefix of ``request``, from the shortest to the longest.

    It covers what the server puts before the messages in a prefix, too: the
    model, the output schema, and the reasoning effort.
    """
    settings = [request.get("model"), request.get("reasoning_effort"), str(request.get("response_format"))]
    digest = hashlib.sha256(json.dumps(settings).encode())
    keys = []
    for message in request["messages"]:
        digest.update(b"\0" + str(message.get("role")).encode())
        content = message.get("content")
        for part in content if isinstance(content, list) else [content]:
            digest.update(b"\0" + json.dumps(part, sort_keys=True).encode())
            if isinstance(part, dict) and _BREAKPOINT in part:
                keys.append(digest.hexdigest()[:32])
    return keys


def with_cache_fields(request: dict[str, Any], keys: Sequence[str]) -> dict[str, Any]:
    """``request`` with the parameters that make the server cache its marked prefixes, and only those.

    ``keys`` are its :func:`prefix_keys`.  The shortest prefix is the most
    shared one; its key becomes the ``prompt_cache_key``, by which the server
    routes the requests that share it to the same machine.
    """
    request = {**request, "prompt_cache_options": {"mode": "explicit"}}
    if keys:
        request["prompt_cache_key"] = f"mind2web2-{keys[0]}"
    return request


def without_cache_fields(request: dict[str, Any]) -> dict[str, Any]:
    """``request`` without the parameters and marks of prompt caching, for a server that does not accept them."""
    request = {name: value for name, value in request.items() if not name.startswith("prompt_cache_")}
    request["messages"] = [
        {**message, "content": [{name: value for name, value in part.items() if name != _BREAKPOINT}
                                for part in message["content"]]}
        if isinstance(message.get("content"), list) else message
        for message in request["messages"]
    ]
    return request


class PrefixGate:
    """Lets one request write a prefix to the prompt cache before the others that share it are sent.

    ``async with gate.turn(keys)`` surrounds the sending of a request whose
    marked prefixes have these :func:`prefix_keys`.  It waits while another
    request is writing one of them, and passes at once when each was written or
    read within the last :data:`LIFETIME_SECONDS`.  If the request that writes a
    prefix fails or is cancelled, the next one takes its place.
    """

    def __init__(self) -> None:
        self._last_use: dict[str, float] = {}
        self._writing: dict[str, asyncio.Event] = {}  # set once the request that writes the prefix has ended

    @asynccontextmanager
    async def turn(self, keys: Sequence[str]) -> AsyncIterator[None]:
        while (writing := next((self._writing[key] for key in keys if key in self._writing), None)) is not None:
            await writing.wait()
        ended = asyncio.Event()
        missing = [key for key in keys if time.monotonic() - self._last_use.get(key, -math.inf) >= LIFETIME_SECONDS]
        self._writing.update(dict.fromkeys(missing, ended))
        try:
            yield
            self._last_use.update(dict.fromkeys(keys, time.monotonic()))
        finally:
            for key in missing:
                del self._writing[key]
            ended.set()
