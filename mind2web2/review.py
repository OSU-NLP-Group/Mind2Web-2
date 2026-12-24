"""An agent's captured pages, for whoever checks them before the evaluation: a person or a coding agent.

Evaluation judges an answer by what was captured of the pages that it cites.  So
a page that the crawler could not capture, or of which it captured a bot check
instead of the content, costs an answer its score although the answer is right.
:class:`AgentPages` lists the pages with what seems wrong with them
(:class:`Finding`) and with the passages that cite them, and keeps what is
captured or decided about them.  The app (``mind2web2 review``) and the commands
of ``mind2web2 pages`` show and change pages through it.

All of this is in the tasks' caches
(:class:`~mind2web2.utils.cache_filesys.CacheFileSys`), so several programs can
work on them at the same time.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Hashable, Iterable, Iterator, List, Literal, NamedTuple, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from .citations import Line, Passage, passages, read_answer
from .crawl import cited_pages
from .submission import list_answer_files
from .utils.cache_filesys import INDEX_FILE, CacheFileSys, Entry
from .utils.page_info_retrieval import SHORT_PAGE_CHARS, Capture, detect_block
from .utils.url_tools import page_key, web_url

# Values of Entry.review.  The Cache Manager, which this module replaced, also wrote "fixed" for a page that a person
# had captured, and "recaptured" for one that nobody had looked at yet.
ACCEPTED = "ok"
FLAGGED = "flagged"
_ACCEPTED = (ACCEPTED, "fixed")


class Finding(NamedTuple):
    """What the state of a page or its text tells about it."""

    kind: Literal["pending", "refused", "failed", "flagged", "check", "login", "error", "empty", "missing"]
    message: str

    @property
    def needs_attention(self) -> bool:
        """Whether capturing the page again may help; the capture of a page that does not exist is right."""
        return self.kind != "missing"


def _wording(*phrases: str) -> re.Pattern:
    return re.compile("|".join(phrases).replace(" ", r"\s+"), re.IGNORECASE)


# What sites and browsers show instead of a page's content.  Only short pages are searched for it: a longer page has
# content, and articles use the same words.
_CHECK = _wording(
    r"robot or human", r"verify (?:that )?you are (?:not )?an? (?:ro)?bot", r"prove your humanity",
    r"(?:complete|solve) the captcha", r"(?:complete|pass) the (?:security )?verification", r"verification required",
    r"access (?:to this (?:page|site|website) )?(?:has been |is |was )?(?:denied|blocked|restricted)", r"403 forbidden",
    r"(?:you|request|ip|address) (?:have|has|was|were|is|are) (?:been )?blocked", r"security by cloudflare",
    r"cloudflare ray id", r"(?:unusual|suspicious) (?:traffic|activity)", r"security check (?:failed|required)",
    r"安全验证", r"人机验证",
)
_LOGIN = _wording(
    r"(?:log|sign) ?in to (?:continue|view|see|read|use|access)", r"please (?:log|sign) ?in",
    r"you (?:must|need to|have to) (?:be logged|log|sign) ?in", r"(?:login|sign-in) required",
    r"(?:create an account|sign up|join) to (?:continue|view|see|read)", r"请(?:先)?登录",
)
_ERROR = _wording(
    r"(?:500|501|502|503|504) (?:internal server error|not implemented|bad gateway|service (?:temporarily )?unavailable|"
    r"gateway time-?out)", r"(?:internal server|bad gateway|application) error", r"too many requests",
    r"rate limit(?:ed| exceeded)", r"site can.t be reached", r"connection (?:has )?timed out",
    r"(?:is )?temporarily unavailable", r"something went wrong", r"unavailable (?:on|in) this browser",
    r"browser is (?:not supported|out of date)", r"此?网页无法(?:正常)?(?:运作|访问)",
)
_MISSING = _wording(
    r"404 (?:error|not found|- )", r"error 404", r"page (?:was |is |could )?not (?:be )?found",
    r"(?:page|link|url|listing|item) (?:you|that) .{0,60}(?:not|n.t) (?:be found|exist|available)",
    r"(?:can.t|can ?not|couldn.t|could not|unable to) (?:seem to )?find (?:the|that|this|your) (?:page|link|listing|item|article|profile)",
    r"(?:page|listing|item|article|profile) (?:does not|doesn.t|no longer) exists?",
    r"(?:is|are) (?:no longer available|not available anymore)",
)
# The first heading of a page that does not exist; it is enough, however long the page is
_HEADING = re.compile(r"^#+ +(.+)$", re.MULTILINE)
_MISSING_HEADING = _wording(r"(?:error )?404(?: error)?", r"(?:404\W+)?(?:(?:the |this )?page (?:was |could )?not (?:be )?found|not found)")
_LOGIN_PATH = re.compile(r"/(?:log-?in|sign-?in|authwall|sso|auth)(?:[/._?-]|$)", re.IGNORECASE)
_IMAGE_PATH = re.compile(r"\.(?:avif|gif|jpe?g|png|svg|webp)$", re.IGNORECASE)


def find_in_page(text: str, url: str, final_url: str = "", title: str = "", status: Optional[int] = None
                 ) -> Optional[Finding]:
    """What the text of a web page, opened at ``url`` and shown at ``final_url``, tells about it."""
    heading = _HEADING.search(text)
    if heading is not None and _MISSING_HEADING.fullmatch(heading[1].strip(" .!*")):
        return Finding("missing", "The site says that the page does not exist")
    text = " ".join(text.split())
    if len(text) >= SHORT_PAGE_CHARS:
        return None
    if refusal := detect_block(status, title, text):
        return Finding("check", f"The site refused the browser: {refusal}")
    if not text:
        return None if _IMAGE_PATH.search(urlsplit(url).path) else Finding("empty", "The page has no text")
    if match := _CHECK.search(text):
        return Finding("check", f"Reads like a bot check or a refusal: “{match[0]}”")
    before, after = urlsplit(url).path, urlsplit(final_url).path
    if _LOGIN_PATH.search(after) and not _LOGIN_PATH.search(before):
        return Finding("login", "The site asked to log in")
    if match := _LOGIN.search(text):
        return Finding("login", f"Asks to log in: “{match[0]}”")
    if status in (404, 410) or _MISSING.search(text):
        return Finding("missing", "The site says that the page does not exist")
    if match := _ERROR.search(text):
        return Finding("error", f"Reads like an error page: “{match[0]}”")
    if final_url and len(before.strip("/")) > 1 and not after.strip("/"):
        return Finding("missing", "The site sent the browser to its start page instead")
    return None


@dataclass(frozen=True)
class CapturedPage:
    """A page that an agent's answer to a task cites, or that is in the cache of the task."""

    id: str
    """Eight hexadecimal digits, the same in every run of a command; a page of two tasks has two."""
    task_id: str
    entry: Entry
    """The entry of the page in the cache; ``pending`` also if it has none, since it was never captured."""
    finding: Optional[Finding]
    cited_by: Tuple[int, ...]
    """The runs whose answers cite the page."""

    @property
    def url(self) -> str:
        return self.entry.url

    @property
    def accepted(self) -> bool:
        """Whether a person or an agent has looked at the page and wants it to stay as it is."""
        return self.entry.review in _ACCEPTED

    @property
    def needs_attention(self) -> bool:
        return self.finding is not None and self.finding.needs_attention and not self.accepted

    @property
    def looks_right(self) -> bool:
        """Whether something is stored that only a person can find wrong, and so only they can tell what is better."""
        return self.entry.stored and (self.finding is None or self.finding.kind in ("flagged", "missing"))

    @property
    def status(self) -> str:
        """``accepted``, or the kind of the finding, or else ``ready``."""
        return "accepted" if self.accepted else self.finding.kind if self.finding else "ready"


def agent_names(cache_dir: Path, answers_dir: Path) -> List[str]:
    """The agents that have answers or a cache."""
    return sorted({directory.name for root in (Path(cache_dir), Path(answers_dir)) if root.is_dir()
                   for directory in root.iterdir()
                   if directory.is_dir() and not directory.name.startswith(".") and directory.name != "logs"})


class PageNotFound(LookupError):
    """No page has the ID or the URL."""


class _Answer(NamedTuple):
    state: Tuple[int, ...]  # tells whether the file has changed
    lines: List[Line]
    passages: Dict[str, List[Passage]]


class AgentPages:
    """The pages of an agent, read again whenever they are asked for, so that they show what other programs changed.

    Raises ``ValueError`` for a task whose cache cannot be read.
    """

    def __init__(self, agent: str, cache_dir: Path, answers_dir: Path):
        self.agent = agent
        self.cache_dir = Path(cache_dir) / agent
        self.answers_dir = Path(answers_dir) / agent
        self._caches: Dict[str, CacheFileSys] = {}
        self._answers: Dict[Path, _Answer] = {}
        # A page's files never change, so what was found in them is kept by their name
        self._findings: Dict[Tuple[str, str, str], Optional[Finding]] = {}

    def task_ids(self) -> List[str]:
        """The tasks that the agent has answers to, or a cache of."""
        found = {directory.name for root in (self.answers_dir, self.cache_dir) if root.is_dir()
                 for directory in root.iterdir() if directory.is_dir() and not directory.name.startswith(".")}
        return sorted(task_id for task_id in found if self.runs(task_id) or self._has_entries(task_id))

    def runs(self, task_id: str) -> List[int]:
        """The runs of a task that have an answer."""
        return [answer.run for answer in list_answer_files(self.answers_dir / task_id)]

    def cache(self, task_id: str) -> CacheFileSys:
        if task_id not in self._caches:
            self._caches[task_id] = CacheFileSys(self.cache_dir / task_id)
        return self._caches[task_id]

    def pages(self, task_id: str) -> List[CapturedPage]:
        """The pages of a task in the order in which its answers cite them, and then those that no answer cites."""
        entries = {page_key(entry.url): entry for entry in self.cache(task_id).entries()}
        cited: Dict[str, List[int]] = {}
        for run in self.runs(task_id):
            for key in dict.fromkeys(self.listed_as(task_id, key) for key in self._answer(task_id, run).passages):
                cited.setdefault(key, []).append(run)
        spellings = {} if cited.keys() <= entries.keys() else {
            page_key(urls[0]): urls[0] for urls in cited_pages(self.answers_dir.parent, self.agent, task_id)}
        listed = []
        for key in [*cited, *(key for key in entries if key not in cited)]:
            entry = entries.get(key) or Entry(spellings.get(key, key), "pending")
            page_id = hashlib.sha256(f"{task_id} {key}".encode()).hexdigest()[:8]
            listed.append(CapturedPage(page_id, task_id, entry, self._look_at(task_id, entry),
                                       tuple(cited.get(key, ()))))
        return listed

    def listed_as(self, task_id: str, key: str) -> str:
        """The key of the page that is listed for a cited one: its own, or that of a page that was redirected to it."""
        cache = self.cache(task_id)
        if cache.entry(key) is None and (entry := cache.lookup(key)) is not None:
            return page_key(entry.url)
        return key

    def state(self, task_id: str) -> Hashable:
        """Differs whenever the pages of a task, or its answers, may have changed."""
        files = [self.cache_dir / task_id / INDEX_FILE,
                 *(self._answer_file(task_id, run) for run in self.runs(task_id))]
        return tuple((path.name, *_file_state(path)) for path in files)

    def find(self, reference: str, task_ids: Optional[Sequence[str]] = None) -> List[CapturedPage]:
        """The page with this ID, or the pages with this URL in any spelling, one per task that has it."""
        key = page_key(reference)
        pages = (page for task_id in task_ids for page in self.pages(task_id)) if task_ids else self.every_page()
        found = [page for page in pages if page.id == reference.lower() or page_key(page.url) == key]
        if not found:
            raise PageNotFound(f"No page of {self.agent!r} has the ID or the URL {reference!r}")
        return found

    def every_page(self) -> Iterator[CapturedPage]:
        """The pages of all tasks but those whose cache cannot be read."""
        for task_id in self.task_ids():
            try:
                yield from self.pages(task_id)
            except ValueError:
                continue

    def by_ids(self, ids: Iterable[str]) -> List[CapturedPage]:
        """The pages with these IDs."""
        pages = {page.id: page for page in self.every_page()}
        for page_id in ids:
            if page_id not in pages:
                raise PageNotFound(f"No page of {self.agent!r} has the ID {page_id!r}")
        return [pages[page_id] for page_id in ids]

    def answer(self, task_id: str, run: int) -> List[Line]:
        """The lines of the answer of a run."""
        return self._answer(task_id, run).lines

    def passages(self, page: CapturedPage) -> Dict[int, List[Passage]]:
        """The passages that cite a page, by run."""
        key = page_key(page.url)
        return {run: sorted((passage for cited, found in self._answer(page.task_id, run).passages.items()
                             if self.listed_as(page.task_id, cited) == key for passage in found),
                            key=lambda passage: passage.line.number) for run in page.cited_by}

    # ------------------------------------------------------------------ changes

    def accept(self, page: CapturedPage) -> CapturedPage:
        """Keep a page as it is, although something seems wrong with it."""
        return self._review(page, ACCEPTED)

    def flag(self, page: CapturedPage) -> CapturedPage:
        """Mark a page to be captured again, although nothing seems wrong with it; it is used until then."""
        return self._review(page, FLAGGED)

    def clear(self, page: CapturedPage) -> CapturedPage:
        """Take back what :meth:`accept` or :meth:`flag` did."""
        return self._review(page, "")

    def store(self, page: CapturedPage, capture: Capture, confirmed: bool = False) -> CapturedPage:
        """Keep what was captured of a page; a failure is recorded unless something is stored already.

        ``confirmed`` says that somebody has seen the page as it was captured.
        """
        cache, url = self.cache(page.task_id), page.url
        if capture.pdf is not None:
            cache.put_pdf(url, capture.pdf, capture.final_url)
        elif capture.ok:
            cache.put_web(url, capture.text, *capture.screenshot, final_url=capture.final_url)
        else:
            cache.record_failure(url, capture.error, blocked=capture.blocked)
        if capture.ok and confirmed:
            cache.set_review(url, ACCEPTED)
        return self._again(page)

    def add(self, task_id: str, url: str) -> CapturedPage:
        """List a page that the answers do not cite in a form that is found.

        Raises ``ValueError`` if ``url`` is not the URL of a web page.
        """
        url, cache = web_url(url), self.cache(task_id)
        if cache.entry(url) is None:
            cache.set_pending(url)
        return self.find(url, [task_id])[0]

    def rename(self, page: CapturedPage, url: str) -> CapturedPage:
        """Give a page another URL, under which evaluation then finds what is stored for it.

        Raises ``ValueError`` if ``url`` is not the URL of a web page, or that of another page.
        """
        url, cache = web_url(url), self.cache(page.task_id)
        if cache.entry(page.url) is None:
            raise ValueError(f"Nothing is stored for {page.url}")
        cache.rename(page.url, url)
        return self.find(url, [page.task_id])[0]

    def remove(self, page: CapturedPage) -> bool:
        """Delete what the cache holds for a page; returns whether there was something."""
        return self.cache(page.task_id).remove(page.url)

    # ------------------------------------------------------------------ internals

    def _review(self, page: CapturedPage, review: str) -> CapturedPage:
        cache = self.cache(page.task_id)
        if cache.entry(page.url) is None:
            cache.set_pending(page.url)
        cache.set_review(page.url, review)
        return self._again(page)

    def _again(self, page: CapturedPage) -> CapturedPage:
        return self.find(page.url, [page.task_id])[0]

    def _has_entries(self, task_id: str) -> bool:
        try:
            return bool(self.cache(task_id).entries())
        except ValueError:  # which whoever asks for the pages of the task learns
            return True

    def _answer_file(self, task_id: str, run: int) -> Path:
        return self.answers_dir / task_id / f"answer_{run}.md"

    def _answer(self, task_id: str, run: int) -> _Answer:
        path = self._answer_file(task_id, run)
        state = _file_state(path)
        if path not in self._answers or self._answers[path].state != state:
            lines = read_answer(path.read_text(encoding="utf-8", errors="replace"))
            self._answers[path] = _Answer(state, lines, passages(lines))
        return self._answers[path]

    def _look_at(self, task_id: str, entry: Entry) -> Optional[Finding]:
        """What seems wrong with a page."""
        if entry.review == FLAGGED:
            return Finding("flagged", "Marked to be captured again")
        if entry.type == "pending":
            return Finding("pending", "Not captured yet")
        if entry.type == "failed":
            reason = entry.reason.removeprefix("blocked: ")
            return (Finding("refused", f"The site refused the browser: {reason}") if entry.blocked
                    else Finding("failed", f"Could not be loaded: {reason}"))
        if entry.type == "pdf":
            return None
        key = (task_id, entry.file, entry.final_url)
        if key not in self._findings:
            try:
                self._findings[key] = find_in_page(self.cache(task_id).text(entry), entry.url, entry.final_url)
            except OSError as exc:
                return Finding("failed", f"What was captured cannot be read: {exc}")
        return self._findings[key]


def _file_state(path: Path) -> Tuple[int, ...]:
    """Tells whether a file has been changed or replaced; empty if there is none."""
    try:
        stat = path.stat()
    except FileNotFoundError:
        return ()
    return stat.st_mtime_ns, stat.st_size, stat.st_ino
