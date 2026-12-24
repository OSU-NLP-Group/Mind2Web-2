"""Captures made in another browser: which files are taken, and what a saved page cannot do on this computer."""
from __future__ import annotations

import asyncio

import pytest

from judging import pdf_bytes, png
from local_site import LocalSite
from mind2web2.capture_files import read_files


@pytest.fixture
def read(tmp_path):
    """Reads files with the given names and contents."""
    def read(**files: bytes):
        paths = [tmp_path / name.replace("_", ".") for name in files]
        for path, content in zip(paths, files.values()):
            path.write_bytes(content)
        return asyncio.run(read_files(paths))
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
