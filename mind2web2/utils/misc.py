"""Small helpers for text."""
import re
import textwrap


def normalize_url_markdown(url: str) -> str:
    """``url`` as it is meant in a Markdown text: without surrounding whitespace and Markdown's escape backslashes."""
    return re.sub(r'\\([_()[\]*#!&?])', r'\1', url.strip())


def text_dedent(text: str) -> str:
    """``text`` without the indentation that all its lines share, and without leading and trailing blank lines."""
    return textwrap.dedent(text).strip()
