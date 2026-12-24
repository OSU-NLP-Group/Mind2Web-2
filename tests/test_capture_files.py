"""Captures made in another browser: which files are taken, and what a saved page cannot do on this computer."""
from __future__ import annotations

import asyncio
import io

import pytest
from PIL import Image

from judging import pdf_bytes, png
from local_site import LocalSite
from mind2web2.capture_files import hint, read_files, with_folders


@pytest.fixture
def write(tmp_path):
    """Writes files with the given contents, and returns their paths."""
    def write(files: dict[str, bytes]):
        paths = [tmp_path / name for name in files]
        for path, content in zip(paths, files.values()):
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(content)
        return paths
    return write


@pytest.fixture
def read(write):
    """Reads files with the given names, with "_" for ".", and contents."""
    def read(**files: bytes):
        return asyncio.run(read_files(write({name.replace("_", "."): content for name, content in files.items()})))
    return read


def test_a_saved_page_neither_runs_nor_loads_anything(read, tmp_path, chromium):
    secret = tmp_path / "secret.txt"
    secret.write_text("a password")
    with LocalSite({}) as site:
        capture = read(page_html=f"""\
<meta charset="utf-8"><title>Prices</title>
<meta http-equiv="refresh" content="0; url={secret.as_uri()}">
<script>document.write("written by a script"); location = {secret.as_uri()!r};</script>
<h1>价格</h1><p>The ticket costs 10 dollars.</p>
<iframe src="{secret.as_uri()}"></iframe><img src="{site.url('/pixel.png')}">""".encode())
        assert site.requests == []
    assert capture.text.split() == ["#", "价格", "The", "ticket", "costs", "10", "dollars."]
    assert capture.final_url is None and len(capture.screenshot) == 1


RED = (255, 0, 0)


def test_a_page_is_shown_with_the_folder_that_was_saved_with_it(write, chromium):
    names = ["a b.png", "a(1).png", "é.png", "a'b.png", "a+b.png", "a{b}.png"]
    [page, *_] = write({
        "The page (1).html": b'<meta charset="utf-8"><link rel="stylesheet" href="./The page (1)_files/styles.css">'
                             b"<h1>Pictures</h1>" + "".join(f'<img src="./The page (1)_files/{name}">' for name in names).encode(),
        "The page (1)_files/styles.css": b"img { display: block; margin-bottom: 20px; }",
        **{f"The page (1)_files/{name}": png(400, 100, RED) for name in names}, "Another page_files/b.png": png()})
    files, folder = with_folders([page])
    assert files == [page] and len(folder) == 7 and with_folders([page, page.with_name("The page (1)_files")]) == (files, folder)
    [screenshot] = asyncio.run(read_files(files, folder)).screenshot
    with Image.open(io.BytesIO(screenshot)) as image:
        column = [image.convert("RGB").getpixel((100, y)) for y in range(image.height)]
    is_red = [red > 200 and green < 60 for red, green, _ in column]
    assert sum(now and not before for before, now in zip([False, *is_red], is_red)) == len(names)


@pytest.mark.parametrize("content, incomplete", [
    (b"<h1>The menu</h1>", False),
    (b"<img alt='' src='/menu.png'>", True),
    (b"<link rel=stylesheet href=https://example.com/menu.css>", True),
    (b'<img src="data:image/png;base64,iVBORw0KGgo=" data-src="/menu.png"><link rel=icon href=/icon.png>', False),
])
def test_a_page_without_its_pictures_and_styles_is_told_from_a_complete_one(write, content, incomplete):
    [page] = write({"page.html": content})
    assert bool(hint([page], {})) == incomplete and not hint([page], {"page_files/menu.png": page})


def test_texts_are_read_in_their_encoding(read, chromium):
    for encoding in ("utf-8", "utf-8-sig", "utf-16"):
        assert read(page_md="Preis: 10 €".encode(encoding), page_png=png()).text == "Preis: 10 €"
    with pytest.raises(ValueError, match="The text in page.md is not in UTF-8"):
        read(page_md="Preis: 10 €".encode("cp1252"), page_png=png())
    page = "<meta charset=windows-1252><h1>Preis: 10 €</h1>".encode("cp1252")
    assert read(page_html=page).text.strip() == read(page_html=page, page_png=png()).text.strip() == "# Preis: 10 €"


@pytest.mark.parametrize("files, problem", [
    ({"page_pdf": pdf_bytes("The menu")[:300]}, "page.pdf is a PDF that cannot be read"),
    ({"page_pdf": pdf_bytes("The menu"), "page_png": png()}, "Give one PDF, one saved page, or pictures"),
    ({"page_mhtml": b"MIME-Version: 1.0", "page_png": png()}, "Give one PDF, one saved page, or pictures"),
    ({"page_md": b"# The menu"}, "a text needs pictures of the page"),
    ({"page_zip": b"PK"}, "page.zip is neither a PDF nor a page saved as MHTML or HTML"),
])
def test_other_files_are_refused(read, files, problem):
    with pytest.raises(ValueError, match=problem):
        read(**files)
