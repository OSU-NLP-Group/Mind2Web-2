"""PDF detection, download, and rendering, for caching cited pages and for evaluation.

* :func:`is_pdf` decides whether a URL serves a PDF, from the URL itself or
  from the headers and first bytes of a single streamed request.
* :func:`download_pdf` downloads a PDF.  It returns nothing if the response is
  something else, so that an HTML page behind a PDF-looking URL is loaded in a
  browser instead of being stored as a broken PDF.
* :func:`pdf_pages` reads a PDF: the text and an image of each page.

All network calls are asynchronous and bounded in time; none blocks the event
loop.
"""
from __future__ import annotations

import asyncio
import logging
import random
from typing import Iterator, List, Optional, Tuple
from urllib.parse import unquote, urlparse

import httpx
import pymupdf
from PIL import Image

from ..utils.url_tools import normalize_url_for_browser

_log = logging.getLogger(__name__)

PDF_MAGIC = b"%PDF-"  # PDF file header
UA_CHROME = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)
USER_AGENT_STRINGS = [
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36',
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36',
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 14_4_1) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36 OPR/109.0.0.0',
]

PROBE_TIMEOUT_SECONDS = 10.0
"""Upper bound for :func:`is_pdf`'s network check."""
DOWNLOAD_TIMEOUT_SECONDS = 60.0
"""Upper bound for one PDF download."""
MAX_PDF_BYTES = 100 * 1024 * 1024
"""Larger downloads are abandoned."""
PROBE_BYTES = 1024
MAX_PAGES = 1000
"""Pages of a PDF that are read, which bounds the time a very long one takes."""
MAX_IMAGE_PAGES = 50
"""Pages of a PDF that are rendered as images."""


def is_pdf_by_suffix(url: str) -> bool:
    """Check if URL likely points to PDF based on path/query patterns."""
    parsed = urlparse(url.lower())
    path = unquote(parsed.path)

    # Direct .pdf extension
    if path.endswith('.pdf'):
        return True

    # Common PDF URL patterns
    pdf_patterns = [
        'arxiv.org/pdf/',
        '/download/pdf',
        '/fulltext.pdf',
        '/article/pdf',
        '/content/pdf',
        'type=pdf',
        'format=pdf',
        'download=pdf',
        '.pdf?',
        '/pdf/',
        'pdfviewer',
    ]

    url_lower = url.lower()
    return any(pattern in url_lower for pattern in pdf_patterns)


async def is_pdf(url: str, logger: Optional[logging.Logger] = None,
                 timeout: float = PROBE_TIMEOUT_SECONDS) -> bool:
    """Whether ``url`` serves a PDF.

    True when the URL looks like a PDF (:func:`is_pdf_by_suffix`).  Otherwise
    a single streamed GET, bounded by ``timeout`` seconds in total, reads the
    response headers and first KiB: a PDF ``Content-Type`` or the ``%PDF-``
    signature means a PDF.  Network errors and timeouts count as "not a PDF",
    so the caller loads the URL in a browser.
    """
    log = logger or _log
    url = normalize_url_for_browser(url)
    if is_pdf_by_suffix(url):
        log.debug(f"URL pattern indicates PDF: {url}")
        return True
    try:
        return await asyncio.wait_for(_probe_is_pdf(url), timeout)
    except Exception as e:  # timeouts, network and protocol errors
        log.debug(f"PDF probe failed for {url}: {type(e).__name__}: {e}")
        return False


async def _probe_is_pdf(url: str) -> bool:
    headers = {"User-Agent": random.choice(USER_AGENT_STRINGS), "Accept": "*/*"}
    async with httpx.AsyncClient(follow_redirects=True, verify=False, timeout=PROBE_TIMEOUT_SECONDS) as client:
        async with client.stream("GET", url, headers=headers) as response:
            if "pdf" in response.headers.get("content-type", "").lower():
                return True
            head = b""
            async for chunk in response.aiter_bytes():
                head += chunk
                if len(head) >= PROBE_BYTES:
                    break
            return head.lstrip().startswith(PDF_MAGIC)


async def download_pdf(url: str) -> Optional[Tuple[bytes, str]]:
    """The PDF at ``url`` and the URL that served it, after redirects; ``None`` unless the response body is a PDF.

    An arXiv URL that returns something else is tried again on
    ``export.arxiv.org``.  A download is abandoned after
    ``DOWNLOAD_TIMEOUT_SECONDS`` or beyond ``MAX_PDF_BYTES``.
    """
    downloaded = await _download(url)
    mirror = url.replace("://arxiv.org", "://export.arxiv.org")
    if downloaded is None and mirror != url:
        downloaded = await _download(mirror)
    return downloaded


async def _download(url: str) -> Optional[Tuple[bytes, str]]:
    headers = {
        "User-Agent": UA_CHROME,
        "Accept": "application/pdf,application/octet-stream;q=0.9,*/*;q=0.8",
    }
    try:
        async with asyncio.timeout(DOWNLOAD_TIMEOUT_SECONDS):
            async with httpx.AsyncClient(follow_redirects=True, verify=False,
                                         timeout=DOWNLOAD_TIMEOUT_SECONDS) as client:
                async with client.stream("GET", url, headers=headers) as response:
                    response.raise_for_status()
                    chunks: List[bytes] = []
                    size = 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > MAX_PDF_BYTES:
                            _log.warning(f"Abandoned download of {url}: larger than {MAX_PDF_BYTES} bytes")
                            return None
                        chunks.append(chunk)
                    final_url = str(response.url)
    except Exception as e:  # timeouts, network errors, HTTP error statuses
        _log.info(f"Download failed for {url}: {type(e).__name__}: {e}")
        return None
    data = b"".join(chunks)
    return (data, final_url) if data.lstrip().startswith(PDF_MAGIC) else None


def pdf_pages(data: bytes, width: int) -> Iterator[Tuple[str, Optional[Image.Image]]]:
    """The text of each page of a PDF, with an image of the page ``width`` pixels wide.

    Yields the first ``MAX_PAGES`` pages, one at a time since images of many
    pages take much memory; from page ``MAX_IMAGE_PAGES`` on, the image is
    ``None``.  Raises an exception, of a type that depends on the damage, at a
    page that cannot be read, or at once if ``data`` is not a readable PDF.
    """
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        if not doc.is_pdf:  # PyMuPDF goes by the content, so it also opens an HTML page
            raise ValueError("the data is not a PDF")
        for number in range(min(MAX_PAGES, doc.page_count)):
            page = doc.load_page(number)
            image = None
            if number < MAX_IMAGE_PAGES:
                zoom = width / page.rect.width
                pixmap = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
                image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
            yield page.get_text("text"), image
