"""Reading PDF files."""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

import pypdfium2
from PIL import Image

MAX_PAGES = 1000
"""Pages of a PDF that are read, which bounds the time a very long one takes."""
MAX_IMAGE_PAGES = 50
"""Pages of a PDF that are rendered as images."""

_PDFIUM = threading.Lock()
"""Held whenever PDFium runs: it crashes the process when two threads use it at once, even on different files."""

logging.getLogger("pypdfium2").setLevel(logging.ERROR)  # it warns about forms of a kind that it does not draw


def is_pdf(data: bytes) -> bool:
    """Whether ``data`` is the beginning of a PDF file; some have other bytes before the PDF header."""
    return b"%PDF-" in data[:1024]


def pdf_is_readable(source: bytes | Path) -> bool:
    """Whether the first page of a PDF can be read; if not, the judge gets nothing of the file."""
    with _PDFIUM:
        try:
            with pypdfium2.PdfDocument(source) as document:
                return len(document) > 0 and document[0].get_textpage() is not None
        except pypdfium2.PdfiumError:
            return False


def pdf_sizes(data: bytes) -> List[Tuple[float, float]]:
    """The width and the height of each page of a PDF; raises :class:`pypdfium2.PdfiumError` if it cannot be read."""
    with _PDFIUM:
        document = pypdfium2.PdfDocument(data)
        try:
            return [document.get_page_size(number) for number in range(len(document))]
        finally:
            document.close()


def pdf_page_image(data: bytes, number: int, width: int) -> Image.Image:
    """The page ``number``, counted from 0, of a PDF as an image ``width`` pixels wide."""
    with _PDFIUM:
        document = pypdfium2.PdfDocument(data)
        try:
            document.init_forms()
            page = document[number]
            return page.render(scale=width / page.get_width()).to_pil().convert("RGB")
        finally:
            document.close()  # and what is still open of it


def pdf_pages(data: bytes, width: int, max_images: Optional[int] = None) -> Iterator[Tuple[str, Optional[Image.Image]]]:
    """The text of each page of a PDF, with an image of the page ``width`` pixels wide.

    Yields the first ``MAX_PAGES`` pages, one at a time since images of many
    pages take much memory; after the first ``max_images`` (by default
    ``MAX_IMAGE_PAGES``), the image is ``None``.  Raises :class:`pypdfium2.PdfiumError` at a page that cannot be
    read, or at once if ``data`` is not a readable PDF.
    """
    with _PDFIUM:
        document = pypdfium2.PdfDocument(data)
    try:
        with _PDFIUM:
            document.init_forms()  # so that images show what is filled in
            count = min(MAX_PAGES, len(document))
        for number in range(count):
            with _PDFIUM:
                page = document[number]
                text = page.get_textpage().get_text_bounded()
                image = None
                if number < (MAX_IMAGE_PAGES if max_images is None else max_images):
                    image = page.render(scale=width / page.get_width()).to_pil().convert("RGB")
                page.close()
            yield text.replace("\r\n", "\n").replace("\x02", "-\n"), image  # \x02 is a hyphen at the end of a line
    finally:
        with _PDFIUM:
            document.close()  # and what is still open of it
