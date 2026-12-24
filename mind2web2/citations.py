"""An answer as it reads, with the pages that each part of it cites.

Answers are Markdown.  A page is cited by a link to it, or by the number of its
reference: many answers put only numbers into their text, and list the URLs at
the end::

    Faker played Sylas in six games. [2]

    [2]: https://lol.fandom.com/wiki/Faker

:func:`read_answer` gives the lines of an answer without their markup, and
:func:`passages` those that cite a page.  Pages are identified by
:func:`~mind2web2.utils.url_tools.page_key`.

The URLs of a line are found first, as the crawler finds them, and only then its
markup.  So every page that the crawler captures is cited somewhere, and no URL
is cut at characters that also have a meaning in Markdown.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, FrozenSet, List, Literal, NamedTuple, Set, Tuple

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


_FENCE = re.compile(r"\s*(```+|~~~+)([^`]*)$")
_LABEL = r"\[\^?([\w.-]{1,40})\]"
# A line that says what a label stands for: "[2]: https://...", "[2] Title. https://...", or "- [2] https://..."
_REFERENCE = re.compile(rf"\s*(?:[-*+]\s+)?{_LABEL}(?!\():?\s*(?=\S)")
_HEADING = re.compile(r"\s{0,3}(#{1,6})\s+")
_ITEM = re.compile(r"(\s*)(?:[-*+]|\d+[.)])\s+(?=\S)")
_RULE = re.compile(r"[\s|:*_-]*$")  # a horizontal rule, the line below the head of a table, or nothing
_PIPE = re.compile(r"(?<!\\)\|")
_GROUP = re.compile(r"\[(\^?\d+(?:\s*[,;–-]\s*\^?\d+)+)\]")  # "[1, 3]" or "[1-3]"
_MARKUP = re.compile(r"\\.|\*\*|(?<!\w)__|__(?!\w)|`+|\[")
_ESCAPE = re.compile(r"\\([!-/:-@\[-`{-~])")
_IMAGE = re.compile(r"!\[([^\[\]]*)\]\([^()]*\)")
_URL = re.compile("\uffff(\\d+)\uffff")  # what stands in a line for a URL: its number between two characters of no text


def read_answer(answer: str) -> List[Line]:
    """The lines of ``answer`` that have content."""
    source = [_Source(line) for line in answer.replace("\uffff", " ").splitlines()]
    labels: Dict[str, Set[str]] = defaultdict(set)  # the pages that each label stands for
    references = set()
    for number, line in enumerate(source):
        if line.urls and (reference := _REFERENCE.match(line.text)):
            labels[reference[1]] |= {page for _, page in line.urls}
            references.add(number)

    lines: List[Line] = []
    fence = ""  # what began the block of code that the line is in
    for number, line in enumerate(source):
        text = line.text
        if fenced := _FENCE.match(text):
            # Some answers are in a block as a whole, which is Markdown
            fence = "" if fence else "markdown" if fenced[2].strip().lower() in ("markdown", "md") else fenced[1]
            if line.urls:
                lines.append(Line(number + 1, "code", 0, line.pieces(text.strip(" \t`~"), {}, markup=False)))
        elif fence not in ("", "markdown"):
            lines.append(Line(number + 1, "code", 0, line.pieces(text, {}, markup=False)))
        elif not _RULE.match(text):
            kind, level, content = "text", 0, text
            if heading := _HEADING.match(text):
                kind, level, content = "heading", len(heading[1]), _without_closing_marks(text[heading.end():])
            elif item := _ITEM.match(text):
                kind, level, content = "item", len(item[1].expandtabs(4)), text[item.end():]
            elif text.lstrip().startswith("|"):
                kind, content = "row", " | ".join(cell.strip() for cell in _PIPE.split(text.strip()[1:].removesuffix("|")))
            lines.append(Line(number + 1, kind, level, line.pieces(content.strip(), labels), number in references))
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


class _Source:
    """A line of the answer's Markdown, in which numbers stand for the URLs (:data:`_URL`)."""

    def __init__(self, line: str):
        self.urls: List[Tuple[str, str]] = []
        """Each URL as the line has it, and the page that it names."""
        parts, end = [], 0
        for start, stop, url in locate_urls(line):
            try:
                web_url(url)
            except ValueError:  # which nothing opens
                continue
            parts += [line[end:start], f"\uffff{len(self.urls)}\uffff"]
            self.urls.append((line[start:stop], page_key(url)))
            end = stop
        self.text = re.sub("<(\uffff\\d+\uffff)>", r"\1", "".join(parts) + line[end:])

    def pieces(self, text: str, labels: Dict[str, Set[str]], markup: bool = True) -> List[Piece]:
        """A part of the line without its markup, if it has any, in pieces that differ in what they cite or in how
        they look."""
        pieces: List[Piece] = []
        bold = False

        def add(part: str, pages: Set[str] = frozenset()) -> None:
            if part and pieces and not pages and pieces[-1][1:] == (bold, frozenset()):
                part = pieces.pop().text + part
            if part:
                pieces.append(Piece(part, bold, frozenset(pages)))

        def add_plain(part: str) -> None:
            """Add text in which only URLs cite pages."""
            end = 0
            for match in _URL.finditer(part):
                add(_ESCAPE.sub(r"\1", part[end:match.start()]) if markup else part[end:match.start()])
                add(self._shown(match[0]), self._pages(match[0]))
                end = match.end()
            add(_ESCAPE.sub(r"\1", part[end:]) if markup else part[end:])

        def standing_for(names: Set[str]) -> Set[str]:
            return set().union(*(labels[name] for name in names if name in labels))

        closed = _closing_brackets(text) if markup else {}
        done = position = 0  # up to where the text has been added, and has been looked at
        while markup and (match := _MARKUP.search(text, position)):
            mark, (start, position) = match[0], match.span()
            if mark in ("**", "__"):
                add_plain(text[done:start])
                bold, done = not bold, position
            elif mark[0] == "`" and (end := text.find(mark, position)) >= 0:
                add_plain(text[done:start])
                add_plain(text[position:end].strip())
                done = position = end + len(mark)
            elif mark == "[" and start in closed:
                link, end, pages = slice(position, closed[start]), closed[start] + 1, None
                after = text[end:end + 1]
                if after == "(" and 0 < closed.get(end, 0) < end + 1000 and _is_target(text[end + 1:closed[end]]):
                    end = closed[end] + 1
                    pages = self._pages(text[start:end])
                elif after == "[" and end in closed and text[link][:50].lstrip("^") not in labels:  # not "[1][2]"
                    if pages := standing_for({text[end + 1:closed[end]].lstrip("^")}):
                        end = closed[end] + 1
                if pages is not None and (pages or after == "("):
                    is_image = text[start - 1:start] == "!"
                    add_plain(text[done:start - is_image])
                    shown = re.sub(r"\*\*|`", "", _IMAGE.sub(r"\1", text[link])).strip() or text[closed[start] + 2:end - 1]
                    add(_ESCAPE.sub(r"\1", self._shown(shown)), pages | self._pages(text[link]))
                    done = position = end
                elif end - start <= 200 and not _URL.search(text, start, end) and (
                        pages := standing_for(_labels_in(text[start:end]))):
                    add_plain(text[done:start])
                    add(text[start:end], pages)
                    done = position = end
        add_plain(text[done:])
        return pieces

    def _shown(self, part: str) -> str:
        """A part of the line with its URLs as the answer has them."""
        return _URL.sub(lambda match: self.urls[int(match[1])][0], part)

    def _pages(self, part: str) -> Set[str]:
        """The pages that the URLs in a part of the line name."""
        return {self.urls[int(number)][1] for number in _URL.findall(part)}


def _without_closing_marks(heading: str) -> str:
    """A heading without the ``#`` marks that may close it, as in ``## Sources ##``."""
    heading = heading.rstrip()
    content = heading.rstrip("#")
    return content if not content or content[-1].isspace() else heading


def _closing_brackets(text: str) -> Dict[int, int]:
    """Where each bracket and each parenthesis of ``text`` that opens is closed."""
    closed: Dict[int, int] = {}
    opened: Dict[str, List[int]] = {"[": [], "(": []}
    for match in re.finditer(r"\\.|[\[\]()]", text):
        if match[0] in opened:
            opened[match[0]].append(match.start())
        elif (positions := opened.get({"]": "[", ")": "("}.get(match[0], ""))):
            closed[positions.pop()] = match.start()
    return closed


def _is_target(text: str) -> bool:
    """Whether the text in the parentheses behind a link's text is where it leads to, and perhaps a title."""
    target, _, title = text.strip().partition(" ")
    return _URL.search(text) is not None or bool(target) and (not title or title.lstrip()[:1] in ("\"", "'", "("))


def _labels_in(text: str) -> Set[str]:
    """The labels in ``text``, with those that a group such as ``[1-3]`` stands for."""
    labels = set(re.findall(_LABEL, text))
    for group in _GROUP.findall(text):
        for part in re.split(r"\s*[,;]\s*", group.replace("^", "")):
            first, _, last = (number.strip() for number in part.replace("–", "-").partition("-"))
            labels |= {str(n) for n in range(int(first), min(int(last or first), int(first) + 50) + 1)}
    return labels
