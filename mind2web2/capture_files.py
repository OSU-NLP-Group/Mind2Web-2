"""Captures made in another browser: a PDF, a saved page, or pictures of the page, perhaps with its text."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Dict, List, Optional

from .utils.page_info_retrieval import BatchBrowserManager, Capture, html_to_markdown
from .utils.pdf import is_pdf

PICTURES = (".png", ".jpg", ".jpeg", ".webp")
SAVED_PAGES = (".mhtml", ".mht", ".html", ".htm")
TEXTS = (".md", ".txt", ".html", ".htm")

logger = logging.getLogger(__name__)


async def read_files(files: List[Path], names: Optional[Dict[Path, str]] = None) -> Capture:
    """The capture that ``files`` hold.

    That is a PDF; a page saved as MHTML or HTML, which is then rendered; or
    pictures of the page from top to bottom, with a file of its text or without
    one.  ``names`` are the names under which the person knows the files.
    Raises ``ValueError`` if they are none of these.
    """
    pictures = [file for file in files if file.suffix.lower() in PICTURES]
    others = [file for file in files if file not in pictures]
    if len(others) > 1 or not files:
        raise ValueError("Give one PDF, one saved page, or pictures of the page with at most one file of its text")
    if not others:
        return Capture(text="", screenshot=[picture.read_bytes() for picture in pictures])
    [file] = others
    name = (names or {}).get(file) or file.name
    kind, data = file.suffix.lower(), file.read_bytes()
    if is_pdf(data):
        return Capture(pdf=data)
    if pictures and kind in TEXTS:
        text = data.decode("utf-8", errors="replace")
        return Capture(text=html_to_markdown(text) if kind in SAVED_PAGES else text,
                       screenshot=[picture.read_bytes() for picture in pictures])
    if kind not in SAVED_PAGES:
        raise ValueError(f"{name} is neither a PDF nor a page saved as MHTML or HTML"
                         + (", and a text needs pictures of the page" if kind in TEXTS else ""))
    async with BatchBrowserManager(max_retries=1) as browser:
        capture = await browser.capture(file.resolve().as_uri(), logger)
    if not capture.ok:
        raise ValueError(f"{name} shows no page: {capture.error}")
    capture.final_url = None
    return capture
