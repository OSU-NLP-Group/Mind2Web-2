"""Captures made in another browser: a PDF, a saved page, or pictures of the page, perhaps with its text."""
from __future__ import annotations

import base64
import codecs
import logging
import mimetypes
import re
import tempfile
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Tuple
from urllib.parse import quote

from .utils.page_info_retrieval import BatchBrowserManager, Capture
from .utils.pdf import is_pdf, pdf_is_readable

PICTURES = (".png", ".jpg", ".jpeg", ".webp")
ARCHIVES = (".mhtml", ".mht")
HTML = (".html", ".htm")
TEXTS = (".md", ".txt", *HTML)

# A part of an MHTML file, and where the page in it seems to be.  With other line ends than CRLF, Chrome shows nothing
_PART = b"--part\nContent-Type: %s\nContent-Transfer-Encoding: base64\nContent-Location: %s\n\n%s\n"
_LOCATION = "https://page.invalid/"
_KEPT_IN_A_PATH = "/!$&'()*+,:;=@[]|~"  # by a browser; it finds a part only by exactly the address that a page refers to

# An image or a stylesheet that an HTML page takes from somewhere else than itself
_REFERENCE = re.compile(rb"""<img\b[^>]*?(?<![\w-])src\s*=\s*["']?(?!data:|["'\s>])"""
                        rb"""|<link\b[^>]*?(?<![\w-])rel\s*=\s*["']?stylesheet""", re.IGNORECASE)

logger = logging.getLogger(__name__)


def with_folders(paths: Iterable[Path]) -> Tuple[List[Path], Dict[str, Path]]:
    """The files among ``paths``, and what is in folders that belong to them, by the path from there.

    A browser puts the pictures and styles of a page that it saves as “Webpage,
    Complete” into a folder next to the file.  It is found if it is not given.
    """
    folders = dict.fromkeys(path for path in paths if path.is_dir())
    files = [path for path in paths if path not in folders]
    folders.update(dict.fromkeys(file.with_name(f"{file.stem}_files") for file in files if file.suffix.lower() in HTML))
    return files, {file.relative_to(folder.parent).as_posix(): file for folder in folders if folder.is_dir()
                   for file in sorted(folder.rglob("*")) if file.is_file() and not file.is_symlink()}


async def read_files(files: List[Path], folder: Optional[Mapping[str, Path]] = None,
                     names: Optional[Dict[Path, str]] = None) -> Capture:
    """The capture that ``files`` hold.

    That is a PDF; a page saved as MHTML or HTML, which is then rendered; or
    pictures of the page from top to bottom, with a file of its text or without
    one.  ``folder`` holds what was saved with an HTML page (see
    :func:`with_folders`), and ``names`` are those by which the person knows the
    files.  Raises ``ValueError`` if they are none of these.
    """
    pictures = [file for file in files if file.suffix.lower() in PICTURES]
    others = [file for file in files if file not in pictures]
    if len(others) > 1 or not files or (pictures and others and others[0].suffix.lower() not in TEXTS):
        raise ValueError("Give one PDF, one saved page, or pictures of the page with at most one file of its text")
    screenshot = [picture.read_bytes() for picture in pictures]
    if not others:
        return Capture(text="", screenshot=screenshot)
    [file] = others
    name = (names or {}).get(file) or file.name
    kind, data = file.suffix.lower(), file.read_bytes()
    if kind in HTML and not is_pdf(data):
        page = await _render(_archive(data, folder or {}), name)
        return Capture(text=page.text, screenshot=screenshot or page.screenshot)
    if pictures:
        return Capture(text=_decode(data, name), screenshot=screenshot)
    if is_pdf(data):
        if not pdf_is_readable(data):
            raise ValueError(f"{name} is a PDF that cannot be read. Is it complete, and does it open without a password?")
        return Capture(pdf=data)
    if kind not in ARCHIVES:
        raise ValueError(f"{name} is neither a PDF nor a page saved as MHTML or HTML"
                         + (", and a text needs pictures of the page" if kind in TEXTS else ""))
    return await _render(data, name)


def hint(files: List[Path], folder: Mapping[str, Path]) -> str:
    """What to tell somebody who has stored ``files``, if something of the page is missing in them."""
    if len(files) == 1 and files[0].suffix.lower() in HTML and not folder and _REFERENCE.search(files[0].read_bytes()):
        return ("The pictures and styles of the page are not in the file. To keep them, store it together with the folder "
                "that the browser saved next to it, or save the page as PDF or as “Webpage, Single File”.")
    return ""


def _decode(data: bytes, name: str) -> str:
    """The text in a file, in the encoding that its first bytes tell or else in UTF-8."""
    encoding = ("utf-8-sig" if data.startswith(codecs.BOM_UTF8) else
                "utf-16" if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else "utf-8")
    try:
        return data.decode(encoding)
    except UnicodeDecodeError:
        raise ValueError(f"The text in {name} is not in UTF-8. Save it in this encoding, and store it again.") from None


def _archive(page: bytes, folder: Mapping[str, Path]) -> bytes:
    """An MHTML file with an HTML page and what was saved with it."""
    parts = [("text/html", _LOCATION, page)]
    for path, file in folder.items():
        parts.append((mimetypes.guess_type(path)[0] or "application/octet-stream",
                      _LOCATION + quote(path, safe=_KEPT_IN_A_PATH), file.read_bytes()))
    return b"".join([
        b"MIME-Version: 1.0\nContent-Type: multipart/related; type=\"text/html\"; boundary=\"part\"\n\n",
        *(_PART % (kind.encode(), location.encode(), base64.encodebytes(content)) for kind, location, content in parts),
        b"--part--\n"]).replace(b"\n", b"\r\n")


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
