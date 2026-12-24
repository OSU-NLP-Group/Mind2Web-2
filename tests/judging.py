"""Helpers for tests of judge requests: a scripted judge, a cache with one page, and an extractor or verifier on them."""
from __future__ import annotations

import asyncio
import io
import logging

from PIL import Image

from mind2web2.config import EvaluatorConfig
from mind2web2.eval_toolkit import BinaryEvalResult
from mind2web2.llm_client import JudgeUsage
from mind2web2.pages import PageLoader
from mind2web2.utils.cache_filesys import CacheFileSys

LOGGER = logging.getLogger("test")
URL = "https://example.com/page"


class ScriptedJudge:
    """Answers with the given outcomes in order, repeating the last one, and records every request.

    An outcome is an exception to raise, a bool for a verdict, a model instance
    for an extraction, or a function of the request that returns one of these.
    """

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.requests: list[dict] = []

    async def async_response(self, count_token: bool = False, **request):
        self.requests.append(request)
        await asyncio.sleep(0)  # as a real request, let others run meanwhile
        outcome = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if callable(outcome):
            outcome = outcome(request)
        if isinstance(outcome, BaseException):
            raise outcome
        if isinstance(outcome, bool):
            outcome = BinaryEvalResult(reasoning=f"scripted {outcome}", result=outcome)
        return (outcome, {"input_tokens": 1, "output_tokens": 1}) if count_token else outcome

    def parts(self, index: int = -1) -> list[dict]:
        """The content parts of a request's user message."""
        return self.requests[index]["messages"][-1]["content"]


CONTENT = "The content of a page. " * 20
"""As much text as a page has that seems right."""


def png(width: int = 40, height: int = 30, color=(220, 0, 0)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="PNG")
    return buffer.getvalue()


def pdf_bytes(*pages: str, size: tuple[int, int] = (600, 800)) -> bytes:
    """A PDF with the given text on each of its pages."""
    kids = " ".join(f"{4 + 2 * number} 0 R" for number in range(len(pages)))
    objects = ["<</Type /Catalog /Pages 2 0 R>>", f"<</Type /Pages /Count {len(pages)} /Kids [{kids}]>>",
               "<</Type /Font /Subtype /Type1 /BaseFont /Helvetica>>"]
    for text in pages:
        content = f"BT /F1 12 Tf 72 {size[1] - 72} Td ({text}) Tj ET"
        objects += [f"<</Type /Page /Parent 2 0 R /MediaBox [0 0 {size[0]} {size[1]}] /Contents {len(objects) + 2} 0 R"
                    f" /Resources <</Font <</F1 3 0 R>>>>>>",
                    f"<</Length {len(content)}>>\nstream\n{content}\nendstream"]
    data, offsets = "%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(data))
        data += f"{number} 0 obj\n{body}\nendobj\n"
    table = "".join(f"{offset:010} 00000 n \n" for offset in offsets)
    return (f"{data}xref\n0 {len(objects) + 1}\n0000000000 65535 f \n{table}"
            f"trailer\n<</Size {len(objects) + 1} /Root 1 0 R>>\nstartxref\n{len(data)}\n%%EOF\n").encode("latin-1")


def page_cache(directory, *urls: str, text: str = "Page text", screenshot: bytes | None = None) -> CacheFileSys:
    """A cache with a page at each of ``urls``, by default at :data:`URL`."""
    cache = CacheFileSys(directory)
    for url in urls or (URL,):
        cache.put_web(url, text, screenshot or png())
    return cache


def page_loader(cache, browser=None, config: EvaluatorConfig | None = None) -> PageLoader:
    return PageLoader(cache, asyncio.Semaphore(2), usage=JudgeUsage(), logger=LOGGER,
                      config=config or EvaluatorConfig(), browser=browser)


def on_judge(cls, judge, cache, *, answer: str = "answer", browser=None, config: EvaluatorConfig | None = None):
    """An ``Extractor`` or ``Verifier`` (``cls``) for ``answer`` whose requests go to ``judge``."""
    return cls(client=judge, task_description="task", answer=answer, pages=page_loader(cache, browser, config),
               logger=LOGGER)
