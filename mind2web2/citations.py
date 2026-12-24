"""An answer as it reads, with the pages that each part of it cites.

Answers are Markdown.  A page is cited by a link to it, or by the number of its
reference: many answers put only numbers into their text, and list the URLs at
the end::

    Faker played Sylas in six games. [2]

    [2]: https://lol.fandom.com/wiki/Faker

:func:`read_answer` gives the lines of an answer without their markup, and
:func:`passages` those that cite a page.  Pages are identified by
:func:`~mind2web2.utils.url_tools.page_key`.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, FrozenSet, List, Literal, NamedTuple, Set

from .utils.url_tools import locate_urls, page_key, web_url


class Piece(NamedTuple):
    """A part of a line: its text as it is displayed, and the pages that it cites, if it is a link or a number."""

    text: str
    bold: bool = False
    pages: FrozenSet[str] = frozenset()


@dataclass(frozen=True)
class Line:
    """A line of an answer, which holds a paragraph, a heading, a list item, or a table row."""

    number: int
    kind: Literal["text", "heading", "item", "row", "code"]
    level: int
    """The level of a heading, or the indentation of a list item."""
    pieces: List[Piece]
    reference: bool = False
    """Whether the line belongs to a list of references: it says which page a number stands for."""

    @property
    def text(self) -> str:
        return "".join(piece.text for piece in self.pieces)

    @property
    def pages(self) -> List[str]:
        """The pages that the line cites, in the order in which it does."""
        return list(dict.fromkeys(page for piece in self.pieces for page in sorted(piece.pages)))


class Passage(NamedTuple):
    """A line that cites a page, with the heading and the list items that it is below."""

    line: Line
    above: List[str]


_LABEL = r"\[\^?([\w.-]{1,40})\]"
# A line that says what a label stands for: "[2]: https://...", "[2] Title. https://...", or "- [2] https://..."
_REFERENCE = re.compile(rf"\s*(?:[-*+]\s+)?{_LABEL}(?!\():?\s*(?=\S)")
_HEADING = re.compile(r"\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_ITEM = re.compile(r"(\s*)(?:[-*+]|\d+[.)])\s+(?=\S)")
_ROW = re.compile(r"\s*\|(.*?)\|?\s*$")
_RULE = re.compile(r"[\s|:*_-]*$")  # a horizontal rule, the line below the head of a table, or nothing
_GROUP = re.compile(r"\[(\^?\d+(?:\s*[,;–-]\s*\^?\d+)+)\]")  # "[1, 3]" or "[1-3]"
_INLINE = re.compile(r"!?\[(?P<link>(?:[^\[\]]|\[[^\[\]]*\])*)\](?:\((?P<target>[^()\s]*(?:\([^()\s]*\)[^()\s]*)*)[^()]*\)|"
                     r"\[(?P<label>[^\[\]]+)\])|(?P<number>\[[^\[\]]{1,40}\])|(?P<bold>\*\*|__)|`(?P<code>[^`]+)`")


def read_answer(answer: str) -> List[Line]:
    """The lines of ``answer`` that have content."""
    source = answer.splitlines()
    labels: Dict[str, Set[str]] = defaultdict(set)  # the pages that each label stands for
    references = set()
    for number, line in enumerate(source):
        if (reference := _REFERENCE.match(line)) and (pages := {page_key(url) for *_, url in _urls_in(line)}):
            labels[reference[1]] |= pages
            references.add(number)

    lines, in_code = [], False
    for number, line in enumerate(source):
        if line.lstrip().startswith("```"):
            in_code = not in_code
        elif in_code:
            lines.append(Line(number + 1, "code", 0, _pieces(line, {}, markup=False)))
        elif not _RULE.match(line):
            kind, level, content = "text", 0, line
            if heading := _HEADING.match(line):
                kind, level, content = "heading", len(heading[1]), heading[2]
            elif item := _ITEM.match(line):
                kind, level, content = "item", len(item[1].expandtabs(4)), line[item.end():]
            elif row := _ROW.match(line):
                kind, content = "row", re.sub(r"\s*(?<!\\)\|\s*", " | ", row[1])
            lines.append(Line(number + 1, kind, level, _pieces(content.strip(), labels), number in references))
    return lines


def passages(lines: List[Line]) -> Dict[str, List[Passage]]:
    """The lines that cite each page; a list of references counts only for pages that no other line cites."""
    found: Dict[str, List[Passage]] = defaultdict(list)
    listed: Dict[str, List[Passage]] = defaultdict(list)
    above: List[Line] = []  # the heading and the list items that the current line is below
    for line in lines:
        if line.kind == "heading":
            above = [line]
        else:
            above = [other for other in above if other.kind == "heading"
                     or line.kind == "item" and other.level < line.level]
        for page in line.pages:
            passage = Passage(line, [other.text for other in above if other is not line])
            (listed if line.reference else found)[page].append(passage)
        if line.kind == "item":
            above.append(line)
    return {page: found.get(page) or listed[page] for page in {**found, **listed}}


def _urls_in(text: str):
    """The URLs of web pages in ``text``, with their positions."""
    for start, end, url in locate_urls(text):
        try:
            web_url(url)
        except ValueError:
            continue
        yield start, end, url


def _labels_in(text: str) -> Set[str]:
    """The labels in ``text``, with those that a group such as ``[1-3]`` stands for."""
    labels = set(re.findall(_LABEL, text))
    for group in _GROUP.findall(text):
        for part in re.split(r"\s*[,;]\s*", group.replace("^", "")):
            first, _, last = (number.strip() for number in part.replace("–", "-").partition("-"))
            labels |= {str(n) for n in range(int(first), min(int(last or first), int(first) + 50) + 1)}
    return labels


def _pieces(text: str, labels: Dict[str, Set[str]], markup: bool = True) -> List[Piece]:
    """``text`` without its markup, if it has any, in pieces that differ in what they cite or how they look."""
    pieces: List[Piece] = []
    bold = False

    def add(part: str, pages: Set[str] = frozenset()) -> None:
        if part and pieces and not pages and pieces[-1][1:] == (bold, frozenset()):
            part = pieces.pop().text + part
        if part:
            pieces.append(Piece(part, bold, frozenset(pages)))

    def add_plain(part: str) -> None:
        end = 0
        for start, stop, url in _urls_in(part):
            add(part[end:start])
            add(part[start:stop], {page_key(url)})
            end = stop
        add(part[end:])

    def standing_for(names: Set[str]) -> Set[str]:
        return set().union(*(labels[name] for name in names if name in labels))

    end = 0
    for match in _INLINE.finditer(text) if markup else ():
        add_plain(text[end:match.start()])
        end = match.end()
        if match["bold"]:
            bold = not bold
        elif match["code"] is not None:
            add(match["code"])
        elif match["number"]:
            add(match["number"], standing_for(_labels_in(match["number"])))
        elif match["label"]:
            add(match["link"], standing_for({match["label"]}))
        else:
            add(match["link"] or match["target"], {page_key(url) for *_, url in _urls_in(match["target"])})
    add_plain(text[end:])
    return pieces
