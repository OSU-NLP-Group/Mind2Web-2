"""Small pictures of captured pages, for looking over many pages at once."""
from __future__ import annotations

import io
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFont
from pypdfium2 import PdfiumError

from .utils.cache_filesys import CacheFileSys, Entry
from .utils.pdf import pdf_page_image

# A sheet has the size that models read without scaling it down much
_COLUMNS, _ROWS = 5, 3
_WIDTH, _HEIGHT = 296, 370  # of a picture
_LABEL, _GAP = 26, 12


def top_of_page(cache: CacheFileSys, entry: Entry, width: int, height: int) -> Image.Image:
    """The top of a captured page, ``width`` pixels wide and at most ``height`` high."""
    if entry.type == "pdf":
        image = pdf_page_image(cache.pdf(entry), 0, width)
    else:
        image = Image.open(io.BytesIO(cache.screenshot(entry)))
        image.draft("RGB", (width, round(image.height * width / image.width)))  # decodes it at a smaller scale
        bottom = min(image.height, round(image.width * height / width))
        image = image.convert("RGB").crop((0, 0, image.width, bottom))
        image = image.resize((width, max(1, round(bottom * width / image.width))), Image.LANCZOS)
    return image.crop((0, 0, width, min(image.height, height)))


def write_sheets(directory: Path, pages: Sequence[Tuple[str, CacheFileSys, Entry]]) -> List[Path]:
    """Write small pictures of pages to a directory, several on a sheet and each under its label.

    Returns the sheet of each page.  A page whose picture cannot be read has an empty place on it.
    """
    def top(page: Tuple[str, CacheFileSys, Entry]) -> Optional[Image.Image]:
        try:
            return top_of_page(*page[1:], _WIDTH, _HEIGHT)
        except (OSError, PdfiumError):
            return None

    directory.mkdir(parents=True, exist_ok=True)
    font, size = ImageFont.load_default(18), _COLUMNS * _ROWS
    digits, written = len(str(-(-len(pages) // size))), []
    with ThreadPoolExecutor(4) as pool:
        for start in range(0, len(pages), size):
            some = pages[start:start + size]
            sheet = Image.new("RGB", (_GAP + _COLUMNS * (_WIDTH + _GAP),
                                      _GAP + -(-len(some) // _COLUMNS) * (_LABEL + _HEIGHT + _GAP)), "#c8ccd2")
            draw = ImageDraw.Draw(sheet)
            for number, ((label, *_), image) in enumerate(zip(some, pool.map(top, some))):
                row, column = divmod(number, _COLUMNS)
                left, upper = _GAP + column * (_WIDTH + _GAP), _GAP + row * (_LABEL + _HEIGHT + _GAP)
                draw.text((left, upper), label, "black", font)
                if image is not None:
                    sheet.paste(image, (left, upper + _LABEL))
            path = directory / f"sheet-{start // size + 1:0{digits}}.jpg"
            sheet.save(path, quality=85, optimize=True)
            written += [path] * len(some)
    return written
