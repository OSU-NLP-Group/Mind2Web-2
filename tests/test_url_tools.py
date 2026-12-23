"""The URLs in an answer's text, the form in which a URL is opened, and when two URLs name the same page."""
from __future__ import annotations

import pytest

from mind2web2.utils.url_tools import page_key, regex_find_urls, web_url


@pytest.mark.parametrize("text, expected", [
    ("[Python](https://en.wikipedia.org/wiki/Python_(programming_language))",
     ["https://en.wikipedia.org/wiki/Python_(programming_language)"]),
    ("See https://en.wikipedia.org/wiki/Python_(programming_language).",
     ["https://en.wikipedia.org/wiki/Python_(programming_language)"]),
    ("(source: https://example.com/page)", ["https://example.com/page"]),
    (r"https://example.com/some\_page\_name", ["https://example.com/some_page_name"]),
    ("Visit https://example.com:8080/path?q=1.", ["https://example.com:8080/path?q=1"]),
    ("https://en.wikipedia.org/wiki/Ender's_Game", ["https://en.wikipedia.org/wiki/Ender's_Game"]),
    ("参见https://example.com/a，以及 https://example.com/b。", ["https://example.com/a", "https://example.com/b"]),
    ("**https://example.com/bold**", ["https://example.com/bold"]),
    ("<https://example.com/auto>", ["https://example.com/auto"]),
    ("www.example.com/page and http://www.example.com/x",
     ["https://www.example.com/page", "http://www.example.com/x"]),
    ("[https://a.com/x](https://a.com/x)", ["https://a.com/x"]),
    ("“https://example.com/q”", ["https://example.com/q"]),
    ("https://www.google.com/maps/place/X/@1.2,3.4,15z?entry=ttu",
     ["https://www.google.com/maps/place/X/@1.2,3.4,15z?entry=ttu"]),
    ("| https://example.com/t | x |", ["https://example.com/t"]),
    ("https://example.com/a?b=c&d=e#frag, then https://example.com/a?b=c&d=e#frag",
     ["https://example.com/a?b=c&d=e#frag"]),
    ("https://example.com/dir/ and 'https://y.com/b'", ["https://example.com/dir/", "https://y.com/b"]),
    ('[t](https://x.com/a "Title")', ["https://x.com/a"]),
    ("no links here, just www and https://", []),
    ("[filter](https://www.example.com/search?filters[type]=book)",
     ["https://www.example.com/search?filters[type]=book"]),
    ("[fonts](https://fonts.googleapis.com/css?family=Roboto|Open+Sans)",
     ["https://fonts.googleapis.com/css?family=Roboto|Open+Sans"]),
    ("|https://a.com/x|https://b.com/y|", ["https://a.com/x", "https://b.com/y"]),
    # "[" and "|" are valid only in the query; elsewhere the URL ends before them.
    ("according to https://example.com/page[1] and more", ["https://example.com/page"]),
    ("https://example.com/page[^1].", ["https://example.com/page"]),
    ("see https://example.com/page([1]) and more", ["https://example.com/page"]),
    ("https://example.com/page#section[2]", ["https://example.com/page#section"]),
    ("https://example.com/s?filters[type]=book#results[2]", ["https://example.com/s?filters[type]=book#results"]),
    ("|https://a.com/x|some text|", ["https://a.com/x"]),
    ("|https://a.com|some text|", ["https://a.com"]),
    (r"| https://example.com/a\|b |", ["https://example.com/a"]),
    ("|https://a.com/x|[link](https://b.com/y)|", ["https://a.com/x", "https://b.com/y"]),
    ("http://[::1]/x[1]", ["http://[::1]/x"]),
    ("[https://a.com/x](https://b.com/y)", ["https://a.com/x", "https://b.com/y"]),
    ("[t](https://a.com/x)(see https://b.com/y)", ["https://a.com/x", "https://b.com/y"]),
    (r"[w](https://en.wikipedia.org/wiki/Foo_\(bar\))", ["https://en.wikipedia.org/wiki/Foo_(bar)"]),
    ("_https://example.com/ital_, ~~https://example.com/strike~~ and https://example.com/a_",
     ["https://example.com/ital", "https://example.com/strike", "https://example.com/a_"]),
    # Without a scheme, a URL needs a path and a known top-level domain.
    ("Source: overleaf.com/gallery/tagged/cv. Also (bbc.co.uk:8080/news?id=1)",
     ["https://overleaf.com/gallery/tagged/cv", "https://bbc.co.uk:8080/news?id=1"]),
    ("参见example.com/a，以及 example.com/b。", ["https://example.com/a", "https://example.com/b"]),
    ("According to gol.gg, photo.jpg/x, Node.js/Express, and/or, 1.5/2.0, U.S./Canada", []),
    ("me@example.com/x, src/example.com/x, and münchen.de/x", []),
    # The text of a link, or a URL cut short, is not the URL.
    ("[example.com/a](https://example.com/a?id=1)", ["https://example.com/a?id=1"]),
    ("example.com/2025/... and example.com/2025/…", []),
])
def test_regex_find_urls(text, expected):
    assert regex_find_urls(text) == expected


@pytest.mark.parametrize("written, opened", [
    ("https://example.com/a?b=c#top", "https://example.com/a?b=c#top"),
    (" example.com/a ", "https://example.com/a"),
    ("HTTP://Example.com/A", "http://Example.com/A"),
    (r"https://example.com/some\_page", "https://example.com/some_page"),
    ("https://example.com/a?utm_source=chatgpt.com&id=1&gclid=x", "https://example.com/a?id=1"),
    ("https://example.com/a?fbclid=x", "https://example.com/a"),
])
def test_web_url_gives_the_form_to_open(written, opened):
    assert web_url(written) == opened


@pytest.mark.parametrize("text", ["", "N/A", "None provided", "about:blank", "javascript:alert(1)", "file:///etc/passwd",
                                  "mailto:me@example.com", "me@example.com", "http://localhost:8000/", "https://",
                                  "http://[::1", "a b.c/d"])
def test_web_url_refuses_what_is_not_the_url_of_a_web_page(text):
    with pytest.raises(ValueError, match="not the URL of a web page|Invalid IPv6 URL"):
        web_url(text)
    assert page_key(text) == text  # which no page has


SAME_PAGE = [
    ["https://example.com/Page", "http://www.example.com/Page/", "example.com/Page", "https://EXAMPLE.com:443/%50age",
     "https://example.com/Page?utm_source=chatgpt.com#section", r"https://example.com\/Page", "https://example.com./Page"],
    ["https://example.com/", "https://www.example.com", "http://example.com:80?", "https://example.com/#top"],
    ["https://example.com/a b", "https://example.com/a%20b", "https://example.com/a%20b?"],
    ["https://example.com/s?q=a b&x=", "https://example.com/s?q=a+b&x=", "https://example.com/s/?q=a%20b&&x="],
    ["https://zh.wikipedia.org/wiki/\u4e2d\u6587", "https://zh.wikipedia.org/wiki/%E4%B8%AD%E6%96%87",
     "https://zh.wikipedia.org/wiki/%e4%b8%ad%e6%96%87"],
    ["https://app.example.com/#/users/1", "http://app.example.com/#/users/1/"],
]
OTHER_PAGES = [
    "https://example.com/page",             # letter case can select another page
    "https://example.com/Page?id=1",
    "https://example.com:8080/Page",
    "https://en.example.com/Page",
    "https://example.com/a%2520b",
    "https://example.com/a%2Fb",            # not the path a/b
    "https://example.com/a/b",
    "https://example.com/search?q=C%23",    # not ?q=C with a fragment
    "https://example.com/search?q=C",
    "https://example.com/s?q=a%26x=",       # not ?q=a&x=
    "https://example.com/s?q=a&x=",
    "https://example.com/s?q=a%2Bb&x=",
    "https://app.example.com/#/users/2",
    "https://app.example.com/#!users",
]


def test_the_page_key_is_the_same_for_the_spellings_of_a_page_and_differs_between_pages():
    keys = [{page_key(url) for url in spellings} for spellings in SAME_PAGE] + [{page_key(url)} for url in OTHER_PAGES]
    assert [len(spellings) for spellings in keys] == [1] * len(keys)
    assert len(set.union(*keys)) == len(keys)
    assert all(page_key(key) == key for key in set.union(*keys))
