"""Reading PDF files."""
from __future__ import annotations

from typing import Iterator, Optional, Tuple

import pymupdf
from PIL import Image

MAX_PAGES = 1000
"""Pages of a PDF that are read, which bounds the time a very long one takes."""
MAX_IMAGE_PAGES = 50
"""Pages of a PDF that are rendered as images."""


def is_pdf(data: bytes) -> bool:
    """Whether ``data`` is the beginning of a PDF file; some have other bytes before the PDF header."""
    return b"%PDF-" in data[:1024]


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
