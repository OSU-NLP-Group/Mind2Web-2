"""URLs: the form to open, the identity of the page they name, and the ones that an answer's text contains."""
import re
from typing import Iterator, List, Optional, Tuple
from urllib.parse import quote, unquote, unquote_plus, urlsplit, urlunsplit

import validators

_SCHEME_RE = re.compile(r"[a-z][a-z0-9+.-]*://", re.IGNORECASE)
_MARKDOWN_ESCAPE_RE = re.compile(r"\\([!-/:-@\[-`{-~])")
# Query parameters that only record how a visitor came to the page
_TRACKING_RE = re.compile(r"utm_\w+|gclid|dclid|gbraid|wbraid|fbclid|msclkid|ttclid|twclid|yclid|igshid|mc_[ce]id|srsltid|"
                          r"_ga|_gl", re.IGNORECASE)
# Characters that mean the same whether percent-encoded or not, in a segment of the path and in the query
_PATH_SAFE = "!$&'()*+,;=:@"
_QUERY_SAFE = "!$'()*,;:@/?"


def web_url(url: str) -> str:
    """``url``, given as an answer or a script writes it, in the form to open.

    A missing scheme becomes ``https``, Markdown's escape backslashes are
    removed, and so are query parameters that only track how a visitor came to
    the page, such as ``utm_source``.  Raises ``ValueError`` unless the result is
    an http(s) URL whose host has a domain, so also for texts such as ``N/A``
    and e-mail addresses.
    """
    url = _MARKDOWN_ESCAPE_RE.sub(r"\1", url.strip())
    parts = urlsplit(url if _SCHEME_RE.match(url) else f"https://{url}")
    if parts.scheme not in ("http", "https") or not re.fullmatch(r"[^\s.@][^\s@]*\.[^\s@]+", parts.netloc):
        raise ValueError(f"not the URL of a web page: {url!r}")
    query = "&".join(p for p in parts.query.split("&") if not _TRACKING_RE.fullmatch(p.partition("=")[0]))
    return urlunsplit(parts._replace(query=query))


def page_key(url: str) -> str:
    """The identity of the page that ``url`` names: a normalized URL, the same for every spelling of the page's URL.

    Spellings may differ in the scheme, ``www.``, a default port, letter case in
    the host, percent-encoding, trailing slashes, tracking parameters
    (:func:`web_url`), and the fragment, unless it is a route that the page's
    script resolves (``#/...`` or ``#!...``).  They do not differ in the letter
    case of the path or the query, since a server may serve different pages for
    those.  The key of a string that is not the URL of a web page is the string
    itself.
    """
    try:
        parts = urlsplit(web_url(url))
    except ValueError:
        return url.strip()
    host = parts.netloc.lower().removeprefix("www.")
    host = host.removesuffix(":80").removesuffix(":443").removesuffix(".")
    path = "/".join(quote(unquote(segment), safe=_PATH_SAFE) for segment in parts.path.split("/")).rstrip("/")
    query = "&".join("=".join(quote(unquote_plus(piece), safe=_QUERY_SAFE) for piece in parameter.split("=", 1))
                     for parameter in parts.query.split("&") if parameter)
    fragment = parts.fragment.rstrip("/") if parts.fragment.startswith(("/", "!")) else ""
    return urlunsplit(("https", host, path, query, fragment))


# A URL runs until whitespace, a delimiter that cannot appear unencoded in a URL,
# or CJK / typographic punctuation.  A backslash may escape ASCII punctuation
# (Markdown), e.g. ``some\_page``; the escape is removed after matching.
_URL_CHAR = (
    r"(?:\\[!-/:-@\[-`{-~]"
    r"|[^\s<>\"`{}\\^\u3000-\u303f\uff01-\uff0f\uff1a-\uff20\uff3b-\uff40\uff5b-\uff65"
    r"\u201c\u201d\u00ab\u00bb\u2026])"
)
# A URL without a scheme or "www." counts only with a path, and only if its host
# ends in a known top-level domain (checked after matching), so that domain and
# file names in prose, such as "gol.gg" or "Node.js/Express", are left alone.
_BARE_HOST = r"(?<![A-Za-z0-9_\u00c0-\u024f/.@:%-])(?:[a-z0-9-]+\.)+[a-z]{2,}(?::\d+)?/"
_URL_START = rf"(?:https?://|(?<![\w/.@-])www\.|{_BARE_HOST})"
_URL_RE = re.compile(rf"{_URL_START}{_URL_CHAR}+", re.IGNORECASE)
_URL_START_RE = re.compile(_URL_START, re.IGNORECASE)
_TRAILING_PUNCTUATION = ".,;:!?*'|("
_CLOSING = {")": "(", "]": "["}
_EMPHASIS = ("~~", "__", "_")  # closing delimiters of Markdown emphasis that a URL can absorb


def _cut_url(match: str) -> str:
    r"""The part of a regex match that is the URL.

    The URL ends before the first closing parenthesis or bracket that it did
    not open, as in ``[text](https://a.com/x)`` or ``(see https://a.com)``,
    and before a ``|`` that starts another URL, as in a Markdown table
    without spaces.  Markdown-escaped characters (``\(``) count like the
    characters they escape.
    """
    depth = {"(": 0, "[": 0}
    i = 0
    while i < len(match):
        char = match[i]
        if char == "\\" and i + 1 < len(match):
            char = match[i + 1]
            step = 2
        else:
            step = 1
        if char in depth:
            depth[char] += 1
        elif char in _CLOSING:
            if depth[_CLOSING[char]] == 0:
                return match[:i]
            depth[_CLOSING[char]] -= 1
        elif char == "|" and _URL_START_RE.match(match, i + step):
            return match[:i]
        i += step
    return match


def _cut_before_bracket_or_pipe(raw: str) -> Optional[str]:
    r"""``raw`` cut before its first ``[`` or ``|`` outside the query, or ``None`` if it has none.

    ``validators.url`` accepts these two characters only in the query;
    elsewhere they are text that follows the URL, such as a footnote marker
    (``page[1]``) or a Markdown table cell border (``page|text``).
    Markdown-escaped characters (``\|``) count like the characters they
    escape.  The cut leaves at least one character after ``https://`` or
    ``www.``, so the ``[`` that opens an IPv6 host is kept.
    """
    host_start = _URL_START_RE.match(raw).end()
    part = "path"  # then "query" after "?", and "fragment" after "#"
    i = host_start
    while i < len(raw):
        escaped = raw[i] == "\\" and i + 1 < len(raw)
        char = raw[i + 1] if escaped else raw[i]
        if char == "?" and part == "path":
            part = "query"
        elif char == "#":
            part = "fragment"
        elif char in "[|" and part != "query" and i > host_start:
            return raw[:i]
        i += 2 if escaped else 1
    return None


def _trim_url(url: str, preceding: str) -> str:
    """Strip sentence punctuation and opening parentheses, which no URL ends with, from the end of a URL,
    and the Markdown emphasis delimiter (``_``, ``__``, ``~~``) that closes one ``preceding``, the text
    before the URL, opened."""
    emphasis = next((d for d in _EMPHASIS if preceding.endswith(d)), None)
    while url:
        if url[-1] in _TRAILING_PUNCTUATION:
            url = url[:-1]
        elif emphasis and url.endswith(emphasis):
            url = url[:-len(emphasis)]
            emphasis = None
        else:
            break
    return url


def _clean_url(raw: str, preceding: str) -> str:
    """``raw`` with Markdown escapes removed and trimmed (:func:`_trim_url`); without a scheme, it gets ``https://``."""
    url = _trim_url(_MARKDOWN_ESCAPE_RE.sub(r"\1", raw), preceding)
    return url if url.lower().startswith(("http://", "https://")) else "https://" + url


def _is_display_text(raw: str, following: str) -> bool:
    """Whether a URL without a scheme only displays a link: a Markdown link's text, or a URL cut short with an ellipsis."""
    return raw.endswith("...") or following.startswith(("](", "\u2026"))


def regex_find_urls(text: str) -> List[str]:
    """Every URL in ``text`` (Markdown or plain), in order of first appearance.

    Finds ``http(s)://`` and ``www.`` URLs, and URLs that begin with their host
    if they have a path (``example.com/page``); the latter two get an
    ``https://`` scheme.  A URL split across lines is found only up to the line
    break.

    Handles Markdown links and autolinks, parentheses inside URLs (kept when
    balanced, as in Wikipedia titles), ``[`` and ``|`` in the query
    (``?filter[type]=x``, ``?family=A|B``), Markdown backslash escapes and
    emphasis around URLs, trailing sentence punctuation, and URLs followed
    directly by CJK punctuation.  A URL that ``validators.url`` rejects is
    cut before its first ``[`` or ``|`` outside the query, where such a
    character is text after the URL, as in a footnote marker (``page[1]``) or
    a table cell border (``page|text``); the text after the cut is searched
    for further URLs.  Only URLs that ``validators.url`` accepts are returned.
    """
    return list(dict.fromkeys(url for _, _, url in locate_urls(text)))


def locate_urls(text: str) -> Iterator[Tuple[int, int, str]]:
    """The URLs that :func:`regex_find_urls` finds, each time they appear, with where they start and end in ``text``."""
    pos = 0
    while (match := _URL_RE.search(text, pos)) is not None:
        preceding = text[max(match.start() - 2, 0):match.start()]
        raw = _cut_url(match.group())
        bare = not raw.lower().startswith(("http://", "https://", "www."))
        url = _clean_url(raw, preceding)
        if not validators.url(url) and (shorter := _cut_before_bracket_or_pipe(raw)) is not None:
            raw, url = shorter, _clean_url(shorter, preceding)
        pos = match.start() + max(len(raw), 1)  # a cut match is scanned again from the cut
        if bare and _is_display_text(raw, text[pos:pos + 2]):
            continue
        if validators.url(url, consider_tld=bare):
            unescaped = _MARKDOWN_ESCAPE_RE.sub(r"\1", raw)
            trimmed = len(unescaped) - len(_trim_url(unescaped, preceding))
            yield match.start(), match.start() + len(raw) - trimmed, url
