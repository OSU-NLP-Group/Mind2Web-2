"""What may be wrong with a cached web page, judged by its text."""
from __future__ import annotations

import re
from typing import List, Literal, NamedTuple, Optional

from mind2web2.utils.page_info_retrieval import SHORT_PAGE_CHARS, detect_block


class Issue(NamedTuple):
    """``definite`` issues call for a new capture of the page, ``possible`` ones for a look at it."""

    severity: Literal["definite", "possible"]
    reasons: List[str]


def _wording(*phrases: str) -> re.Pattern:
    return re.compile("|".join(phrases).replace(" ", r"\s+"), re.IGNORECASE)


# What sites, browsers, and earlier versions of the crawler show instead of a page's content
_DEFINITE = _wording(
    r"robot or human", r"verify you are (?:not )?a (?:ro)?bot", r"access (?:denied|blocked|restricted)", r"403 forbidden",
    r"(?:you have been )?\bblocked\b", r"cloudflare", r"unusual (?:traffic|activity)", r"suspicious activity",
    r"rate limit", r"please complete the (?:verification|captcha)", r"verification required", r"security check failed",
    r"spotify is unavailable on this browser", r"this url could not be loaded \(navigation error\)", r"该网页无法正常运作",
)
_POSSIBLE = _wording(
    r"404 not found", r"500 internal server error", r"site can.t be reached", r"connection timeout",
    r"too many requests", r"captcha", r"security check", r"please verify", r"anti-bot",
)


def issue_in_text(text: str) -> Optional[Issue]:
    """The issue of a web page with this text, with the wording that gives it away.

    A page with no text is a definite issue, and so is a short one that reads
    like a refusal.  A longer page is only a possible issue, since articles may
    use the same words; the crawler draws the line at the same length
    (:func:`~mind2web2.utils.page_info_retrieval.detect_block`).
    """
    if not text.strip():
        return Issue("definite", ["empty content"])
    definite, possible = ([" ".join(match.split()).lower() for match in wording.findall(text)]
                          for wording in (_DEFINITE, _POSSIBLE))
    if not definite and (refusal := detect_block(None, "", text)):
        definite = [refusal]
    if not definite and not possible:
        return None
    severity = "definite" if definite and len(text) < SHORT_PAGE_CHARS else "possible"
    return Issue(severity, list(dict.fromkeys(definite + possible)))
