"""Which passages of an answer cite a page, in the ways in which answers cite pages."""
from __future__ import annotations

import time

import pytest

from mind2web2.citations import passages, read_answer
from mind2web2.crawl import cited_pages
from mind2web2.utils.url_tools import page_key

ANSWER = """\
# Jazz clubs
1. **Blue Note** opened in 1981, see [its site](https://www.bluenote.net/about "About").
   - Address: 131 W 3rd St
     - Source: https://nyc.gov/clubs_(jazz).
2. Smalls is a basement [1, 3], and Mezzrow a parlor [2-3].[^note] It is `cheap` ([review][4]).

| Club | Source |
|------|:-------|
| Vanguard | [site](https://villagevanguard.com/) |

Not a citation: [1965], and an unknown number [9].
```
curl https://example.com/in-code
```
## Sources
[1] Smalls, a history. https://smallslive.com/history
- [2]: https://mezzrow.com/
[3]: <https://jazz.example.com/basement> "Basements"
[4]: https://reviews.example.com/smalls
[^note]: https://notes.example.com/1
[5]: https://never-cited.example.com/
"""


def cited(page: str) -> list[tuple[int, list[str], str]]:
    """The passages that cite a page, with what cites it in angle brackets."""
    return [(passage.line.number, passage.above,
             "".join(f"<{piece.text}>" if page in piece.pages else piece.text for piece in passage.line.pieces))
            for passage in passages(read_answer(ANSWER)).get(page, [])]


def test_links_cite_the_page_that_they_lead_to():
    assert cited("https://bluenote.net/about") == [
        (2, ["Jazz clubs"], "Blue Note opened in 1981, see <its site>.")]
    assert cited("https://villagevanguard.com") == [(9, ["Jazz clubs"], "Vanguard | <site>")]


def test_a_passage_comes_with_the_list_items_that_it_is_below():
    assert cited("https://nyc.gov/clubs_(jazz)") == [
        (4, ["Jazz clubs", "Blue Note opened in 1981, see its site.", "Address: 131 W 3rd St"],
         "Source: <https://nyc.gov/clubs_(jazz)>.")]


def test_numbers_cite_the_page_that_the_list_of_references_gives_them():
    line = "Smalls is a basement {}, and Mezzrow a parlor {}.{} It is cheap ({})."
    for page, marks in {
        "https://smallslive.com/history": ("<[1, 3]>", "[2-3]", "[^note]", "review"),
        "https://mezzrow.com": ("[1, 3]", "<[2-3]>", "[^note]", "review"),
        "https://jazz.example.com/basement": ("<[1, 3]>", "<[2-3]>", "[^note]", "review"),
        "https://notes.example.com/1": ("[1, 3]", "[2-3]", "<[^note]>", "review"),
        "https://reviews.example.com/smalls": ("[1, 3]", "[2-3]", "[^note]", "<review>"),
    }.items():
        assert cited(page) == [(5, ["Jazz clubs"], line.format(*marks))]


def test_a_reference_that_no_passage_uses_is_shown_itself():
    assert cited("https://never-cited.example.com") == [
        (21, ["Sources"], "<[5]>: <https://never-cited.example.com/>")]


def test_an_answer_reads_without_its_markup():
    lines = {line.number: line for line in read_answer(ANSWER)}
    assert (lines[1].kind, lines[1].level, lines[1].text) == ("heading", 1, "Jazz clubs")
    assert [(piece.text, piece.bold) for piece in lines[2].pieces][:2] == [("Blue Note", True), (" opened in 1981, see ", False)]
    assert (lines[3].kind, lines[3].level) == ("item", 3)
    assert (lines[7].kind, lines[7].text) == ("row", "Club | Source")
    assert 8 not in lines and 6 not in lines  # the line below the head of the table, and an empty one
    assert lines[11].text == "Not a citation: [1965], and an unknown number [9]." and not lines[11].pages
    assert (lines[13].kind, lines[13].text) == ("code", "curl https://example.com/in-code")
    assert [number for number, line in lines.items() if line.reference] == [16, 17, 18, 19, 20, 21]


@pytest.mark.parametrize("text, reads", [
    ("See https://v.example.com/watch?v=ab__cd12 and __this__.", "See https://v.example.com/watch?v=ab__cd12 and this."),
    ("[1] https://v.example.com/watch?v=ab__cd12", "[1] https://v.example.com/watch?v=ab__cd12"),
    ("[a talk](https://v.example.com/watch?v=ab__cd12)", "a talk"),
    ("Filter: https://s.example.com/?f[type]=1&f[year]=2", "Filter: https://s.example.com/?f[type]=1&f[year]=2"),
    ("[https://a.example.com/old](https://b.example.com/new)", "https://a.example.com/old"),
    ("[two numbers and a page: [1], https://a.example.com/x]", "[two numbers and a page: [1], https://a.example.com/x]"),
    ("[an odd one] (https://a.example.com/x)", "[an odd one] (https://a.example.com/x)"),
    ("the shop `https://shop.example.com/item/5`", "the shop https://shop.example.com/item/5"),
    ("``` https://a.example.com/x ```", "https://a.example.com/x"),
    ("[**`https`**](https://a.example.com/x) [``](https://b.example.com/y)", "https https://b.example.com/y"),
    ("[![A picture](https://a.example.com/x.png)](https://a.example.com/x)", "A picture"),
    ("| a | https://a.example.com/?q=x|y | b |", "a | https://a.example.com/?q=x|y | b"),
    ("## The language C# ##", "The language C#"),
    ("\\[1\\] and 2 \\* 3 \\_", "[1] and 2 * 3 _"),
])
def test_every_page_that_the_crawler_finds_is_cited_where_it_stands(tmp_path, text, reads):
    [line] = read_answer(text)
    assert line.text == reads
    (tmp_path / "agent" / "task").mkdir(parents=True)
    (tmp_path / "agent" / "task" / "answer_1.md").write_text(text)
    assert set(line.pages) == {page_key(spellings[0]) for spellings in cited_pages(tmp_path, "agent", "task")}


@pytest.mark.parametrize("line", ["[a](" * 40_000, "[" * 80_000 + "]" * 80_000, "# a " + "# " * 80_000 + "b", "|" * 160_000,
                                  "- " + " " * 160_000 + "x", "[a][b](c)`d`**" * 10_000, "[1, 2]" * 30_000])
def test_a_long_line_takes_no_time(line):
    start = time.monotonic()
    read_answer(line)
    assert time.monotonic() - start < 5
