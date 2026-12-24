"""Captures made in another browser: a PDF, a saved page, or pictures of the page, perhaps with its text."""
from __future__ import annotations

import base64
import logging
import tempfile
from pathlib import Path
from typing import Dict, List, Optional

from .utils.page_info_retrieval import BatchBrowserManager, Capture, html_to_markdown
from .utils.pdf import is_pdf, pdf_is_readable

PICTURES = (".png", ".jpg", ".jpeg", ".webp")
ARCHIVES = (".mhtml", ".mht")
HTML = (".html", ".htm")
TEXTS = (".md", ".txt", *HTML)

# An MHTML file with nothing but an HTML page in it, but for its line ends: with others than CRLF, Chrome shows nothing
_ARCHIVE = b"""\
MIME-Version: 1.0
Content-Type: multipart/related; type="text/html"; boundary="page"

--page
Content-Type: text/html
Content-Transfer-Encoding: base64
Content-Location: https://page.invalid/

%s
--page--
"""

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
    if len(others) > 1 or not files or (pictures and others and others[0].suffix.lower() not in TEXTS):
        raise ValueError("Give one PDF, one saved page, or pictures of the page with at most one file of its text")
    if not others:
        return Capture(text="", screenshot=[picture.read_bytes() for picture in pictures])
    [file] = others
    name = (names or {}).get(file) or file.name
    kind, data = file.suffix.lower(), file.read_bytes()
    if pictures:
        text = data.decode("utf-8", errors="replace")
        return Capture(text=html_to_markdown(text) if kind in HTML else text,
                       screenshot=[picture.read_bytes() for picture in pictures])
    if is_pdf(data):
        if not pdf_is_readable(data):
            raise ValueError(f"{name} is a PDF that cannot be read. Is it complete, and does it open without a password?")
        return Capture(pdf=data)
    if kind not in (*ARCHIVES, *HTML):
        raise ValueError(f"{name} is neither a PDF nor a page saved as MHTML or HTML"
                         + (", and a text needs pictures of the page" if kind in TEXTS else ""))
    if kind in HTML:
        data = (_ARCHIVE % base64.encodebytes(data)).replace(b"\n", b"\r\n")
    return await _render(data, name)


async def _render(archive: bytes, name: str) -> Capture:
    """What an MHTML file shows.

    The file comes from the site, and the browser opens it on this computer.  Of
    an MHTML file, it runs no scripts, follows no redirects, and loads nothing
    that is not in the file: neither from the internet nor from this computer.
    """
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder).resolve() / "page.mhtml"
        file.write_bytes(archive)
        async with BatchBrowserManager(max_retries=1) as browser:
            capture = await browser.capture(file.as_uri(), logger)
    if not capture.ok:
        raise ValueError(f"{name} shows no page: {capture.error}")
    if capture.final_url != file.as_uri():
        raise ValueError(f"{name} shows no page of its own, but leads to another one")
    capture.final_url = None
    return capture
