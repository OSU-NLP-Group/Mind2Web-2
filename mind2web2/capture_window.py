"""Captures pages in a visible browser window, in which a person can help where a site asks for one.

:class:`CaptureWindow` opens each page in a tab.  A page that shows its content
is captured at once, as the crawler does it, and its tab is closed.  Where a
site asks for a person, with a CAPTCHA or a login, the tab waits for them.

A waiting tab is the person's.  The program looks at it, but leads it nowhere
unless they ask for that.  It captures the tab by itself only if there is no
doubt that the tab shows the page (see :func:`_doubt`): a site may go on to its
start page after a login, or ask for one more step, and nothing of that may be
stored for the cited page.  Otherwise the person tells what to capture, in a
panel that every waiting tab has (``capture_panel.js``).  Then exactly what the
tab shows at their click is captured, or nothing.

The window is Google Chrome if it is installed, and otherwise the crawler's
Chromium, with a profile of its own that is kept.  So a check that a person has
passed and a login also count for the pages that follow, today and later.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from dataclasses import dataclass, field
from html import escape
from logging import Logger
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Iterable, List, NamedTuple, Optional, Set, Tuple, Union
from urllib.parse import urlsplit

from patchright.async_api import BrowserContext, CDPSession, Dialog, Page, Playwright, async_playwright
from patchright.async_api import Error as PlaywrightError

from .review import find_in_page
from .utils.page_info_retrieval import (FILE_INCOMPLETE, INSTALL_BROWSER, LOAD_SECONDS, SHORT_PAGE_CHARS, TAB_CRASHED,
                                        WINDOW, Capture, Document, Tab)
from .utils.url_tools import page_key, web_url

PROFILE_VARIABLE = "MIND2WEB2_BROWSER_PROFILE"

MAX_LOADING = 4
"""How many pages may load at once, each of another site."""
MAX_TABS = 8
"""How many tabs may be open at once, those that wait for a person included."""
LOOK_EVERY = 0.5
"""How often to look at a tab that waits, in seconds."""

# The states of a job
QUEUED = "queued"
LOADING = "loading"
WAITING = "waiting"  # for a person
STORED = "stored"
FAILED = "failed"
SKIPPED = "skipped"
OVER = (STORED, FAILED, SKIPPED)

# Why a job waits, besides what a site asks for, and what its panel says about that
BY_HAND = "Make the page look as it should"
LOGIN = "The site asks to log in"
ELSEWHERE = "The tab shows another page than the cited one"
LITTLE_TEXT = "This may be the page, but it has little text"
ARRIVES = "The page is loading"
WENT_ON = "The tab went on to something else while it was captured"
PDF_GONE = "The site did not send this PDF once more"
PDF_INCOMPLETE = "The PDF did not arrive completely"
SECOND_TAB = "Is this the page?"
_HINTS = {
    BY_HAND: "Then capture it.",
    ELSEWHERE: "Once the site asks for nothing more, open the cited page. If this is its content at another address, "
               "capture it.",
    LITTLE_TEXT: "Capture it if it is the page, and not one more step on the way there.",
    ARRIVES: "It is captured by itself in a moment.",
    WENT_ON: "Nothing was stored. Capture the tab again once it shows the page.",
    PDF_GONE: "Download it here, and then store the file as this page, in the app or with “mind2web2 pages store”.",
    PDF_INCOMPLETE: "Nothing was stored. Open it again.",
    SECOND_TAB: "Then capture this tab. The one from which it was opened is left out.",
}
_HINT = "Do what the site asks for, and the page is captured by itself. If you cannot, close the tab to leave it out."

# No password manager: a browser that a program starts keeps passwords without real encryption, and its warning about a
# password that is known to attackers covers the page.  And Chrome would block the pages of sites that have no HTTPS
_PREFERENCES = {"credentials_enable_service": False, "https_first_balanced_mode_enabled": False,
                "profile": {"password_manager_enabled": False, "password_manager_leak_detection": False}}

_START_PAGE = """<!doctype html><title>Mind2Web 2</title>
<style>:root {{ color-scheme: light dark }} body {{ font: 17px/1.5 system-ui; max-width: 34em; margin: 12vh auto; padding: 0 1.5em }}
h1 {{ font-size: 1.5em; line-height: 1.25 }}</style>
<h1>Mind2Web 2 captures pages in this window</h1>
<p>A page that shows its content is captured by itself, and its tab closes.</p>
<p>A tab that stays open needs you, for example to pass the site’s check or to log in. A blue panel in it says why, and lets you capture what the tab shows.</p>
<p>What you do here is kept in a profile of its own, apart from your other browser windows: {profile}</p>"""

# What a tab shows
_LOOK = """() => {
    const fields = document.querySelectorAll('input[type=password], input[autocomplete~=one-time-code]');
    return {
        url: location.href,
        title: document.title,
        text: (document.body?.innerText || '').slice(0, 50_000),
        is_pdf: document.contentType === 'application/pdf',
        asks_for_password: [...fields].some((field) => field.checkVisibility()),
        is_complete: document.readyState === 'complete',
    };
}"""
_PANEL = (Path(__file__).parent / "capture_panel.js").read_text(encoding="utf-8")
# Returns what the person has clicked in the panel last, for which the program is now about to act
_HIDE_PANEL = """() => {
    if (!globalThis.panel) return null;
    const {clicked} = panel;
    panel.host.remove();
    panel.clicked = null;
    panel.shown = '';
    return clicked;
}"""


class WindowError(Exception):
    """The browser window could not be opened."""


@dataclass(eq=False)
class Job:
    """A page to capture in the window.

    ``by_hand`` leaves it to the person when to capture the page, for a page
    whose content is not what it should be although nothing seems wrong with it.
    ``owner`` is whatever the caller needs to know the job by.
    ``message`` says what a ``waiting`` job waits for, or why it ``failed``, and
    ``confirmed`` that the person has seen the page as it was captured.
    ``in_vain`` says that it failed because it waited for the person too long.
    """

    url: str
    by_hand: bool = False
    owner: Any = None
    state: str = QUEUED
    message: str = ""
    confirmed: bool = False
    in_vain: bool = False
    captured: bool = False  # so that it is only to be stored, and too late to leave it out
    run: Optional[asyncio.Task] = None  # none until the window is open
    own: str = ""  # the browser's ID of its own tab
    held: List[Tab] = field(default_factory=list)  # that tab, and those that were opened from there
    targets: List[str] = field(default_factory=list)  # the browser's IDs of those that are open
    left: asyncio.Event = field(default_factory=asyncio.Event)  # its own tab is closed
    closed: asyncio.Event = field(default_factory=asyncio.Event)  # the last of its tabs is

    @property
    def over(self) -> bool:
        return self.state in OVER

    @property
    def tabs(self) -> List[Tab]:
        """Those of its tabs that are open, except one to which the site has not answered yet."""
        return [tab for tab in self.held if not tab.page.is_closed()]


class _View(NamedTuple):
    """What a tab shows at a moment."""

    document: Document
    url: str
    problem: Optional[str]
    """What seems to be wrong with the page, whichever it is."""
    is_empty: bool
    """Whether it has hardly any text, and is no picture."""
    text: str
    length: int
    """How many characters of text it has."""
    is_pdf: bool
    asks_for_password: bool
    """Whether there is a field for a password, or for a code that the site has sent."""
    is_complete: bool
    is_touched: bool
    """Whether the person has clicked or typed in the document."""

    def stands_like(self, other: _View) -> bool:
        """Whether nothing has changed since another look."""
        return self == other._replace(is_touched=self.is_touched, text=self.text)

    def still_shows(self, other: _View) -> bool:
        """Whether most of the text that the tab showed at another look is still there."""
        words = set(other.text.split())
        return 2 * len(words.intersection(self.text.split())) >= len(words)


@dataclass
class _Watch:
    """What is known of a waiting job from one look at its tabs to the next."""

    last: Optional[_View] = None
    since: float = 0.0
    """When the document that the first tab shows was first seen."""
    notices: Dict[str, str] = field(default_factory=dict)
    """Why documents were not captured although they were to be, by their IDs."""


class CaptureWindow:
    """A browser window, opened when there is a page to capture and closed after the last one.

    ``store(job, capture)`` keeps what was captured, or records why that failed,
    and ``changed(job)`` is called whenever a job changes its state.
    A job fails if it has waited for ``patience`` seconds, and the person has done
    nothing in the window for so long; ``None`` waits forever.
    """

    def __init__(self, store: Callable[[Job, Capture], Awaitable[None]], logger: Logger,
                 changed: Callable[[Job], None] = lambda job: None,
                 patience: Optional[float] = None, headless: bool = False,
                 channels: Iterable[str] = ("chrome", "chromium"), page_timeout: float = 90.0):
        self.jobs: List[Job] = []
        self._store = store
        self._changed = changed
        self._logger = logger
        self._patience = patience
        self._headless = headless
        self._channels = tuple(channels)
        self._page_timeout = page_timeout
        self._playwright: Optional[Playwright] = None
        self._context: Optional[BrowserContext] = None
        self._browser: Optional[CDPSession] = None
        self._opening = asyncio.Lock()
        self._closing_tab = asyncio.Lock()
        self._loading = asyncio.Semaphore(MAX_LOADING)
        self._tabs = asyncio.Semaphore(MAX_TABS)
        self._sites: Dict[str, asyncio.Event] = {}  # set once the first page of the site is over
        self._site_loading: Dict[str, asyncio.Lock] = {}  # held while a page of the site loads
        self._last_help = 0.0  # when the person last did something in the window
        self._last_left = 0.0  # when they last closed a tab
        self._front: Optional[Job] = None  # whose tab is in front, as far as that is known
        self._targets: Set[str] = set()  # the browser's IDs of all tabs, and of what else it runs
        self._opened: Dict[str, asyncio.Future[Tab]] = {}  # the tabs that jobs have asked for, by these IDs
        self._closing: Set[str] = set()  # the tabs that the program itself closes

    # ------------------------------------------------------------------ what a caller asks for

    async def add(self, jobs: Iterable[Job]) -> None:
        """Capture more pages, those of one site after its first one, so that a check needs to be passed only once.

        They also load one after another: a site may break off the connections of a
        browser that asks for several of its pages at once.

        Raises :class:`WindowError` if the window cannot be opened.
        """
        jobs = list(jobs)
        if all(job.over for job in self.jobs):
            self.jobs.clear()
            self._sites.clear()
        self.jobs += jobs
        for job in jobs:
            self._changed(job)
        try:
            await self._open_window()
        except BaseException:
            self.jobs = [job for job in self.jobs if job not in jobs]
            raise
        for job in jobs:
            if not job.over:  # left out while the window was opening
                site = _site(job.url)
                if site in self._sites:
                    job.run = asyncio.ensure_future(self._run(job, self._sites[site]))
                else:
                    job.run = asyncio.ensure_future(self._run(job))
                    self._sites[site] = over = asyncio.Event()
                    job.run.add_done_callback(lambda _, over=over: over.set())
        self._close_after_the_last()

    async def show(self, job: Job) -> None:
        """Bring the job's tab to the front, the last one if it has several."""
        if job.tabs and not job.over:
            self._front = job
            await _ignore_errors(job.tabs[-1].page.bring_to_front())

    async def skip(self, jobs: Iterable[Job]) -> None:
        """Leave out pages that are not over; one that has been captured is still stored."""
        jobs = [job for job in jobs if not job.over]
        for job in jobs:
            if job is self._front:  # the person is not there, but asks for this somewhere else
                self._front = None
            if job.run is None:
                self._set(job, SKIPPED)
            elif not job.captured:
                job.run.cancel()
        await asyncio.gather(*(job.run for job in jobs if job.run is not None), return_exceptions=True)
        for job in jobs:
            if not job.over:  # cancelled before it had begun
                self._set(job, SKIPPED)

    async def finish(self) -> None:
        """Wait until every page is over."""
        while running := [job.run for job in self.jobs if job.run is not None and not job.run.done()]:
            await asyncio.wait(running)

    async def close(self) -> None:
        """Leave out what is not over, and close the window."""
        await self.skip(self.jobs)
        async with self._opening:
            await self._close_window()

    # ------------------------------------------------------------------ a page

    async def _run(self, job: Job, site_over: Optional[asyncio.Event] = None) -> None:
        """Capture a page and store it, after the first page of its site unless it is that."""
        try:
            if site_over is not None:
                await site_over.wait()
            async with self._tabs:
                capture = await self._capture(job)
            job.captured = True
            await self._store(job, capture)
            self._set(job, STORED if capture.ok else FAILED, capture.error or "")
        except asyncio.CancelledError:
            self._set(job, SKIPPED)
        except Exception as exc:
            self._logger.error(f"Error capturing {job.url}", exc_info=True)
            self._set(job, FAILED, f"{type(exc).__name__}: {exc}".splitlines()[0])
        finally:
            if job is self._front:  # unless the person has gone to another tab meanwhile
                self._front = None
                await self._show_next()
            self._close_after_the_last()

    async def _capture(self, job: Job) -> Capture:
        """What the job's page shows; raises ``CancelledError`` if the person closes its tab, or the window."""
        try:
            capture = await _unless(job.closed, self._steps(job))
            if capture is not None and capture.ok:
                return capture
            files = [await tab.file for tab in job.held if tab.file is not None]
            for file in files:
                if file.ok:  # after which its tab closes
                    return file
            if capture is None:
                if any(tab.has_crashed for tab in job.held):
                    return Capture(error=TAB_CRASHED)
                raise asyncio.CancelledError
            return files[0] if files else capture  # what the browser tells of a tab whose file fails is of no use
        finally:
            for tab in job.tabs:
                await _ignore_errors(tab.close())
            job.held.clear()  # which have the files

    def _hold(self, job: Job, tab: Tab) -> None:
        """Take a tab for one of the job's."""
        def noticed(kind: str) -> None:
            if kind != "move":
                self._last_help = time.monotonic()
            if kind != "frame" and not job.over:  # a script can cause the former, in a tab behind the others
                self._front = job

        async def asked(dialog: Dialog) -> None:
            if dialog.type == "beforeunload":
                await _ignore_errors(dialog.accept())
            elif job.state != WAITING:  # otherwise, the person answers it
                await _ignore_errors(dialog.dismiss())

        job.held.append(tab)
        tab.noticed = noticed
        tab.page.on("dialog", asked)

    async def _steps(self, job: Job) -> Optional[Capture]:
        """Open the page, and capture it at once, or when the person has helped; ``None`` if its tabs are closed."""
        async with self._site_loading.setdefault(_site(job.url), asyncio.Lock()), self._loading:
            self._set(job, LOADING)
            outcome = await _unless(job.left, self._open(job))
        if isinstance(outcome, Capture) or job.closed.is_set():
            return outcome
        outcome = outcome or ARRIVES  # its own tab is closed, but the person goes on in one that was opened from there
        is_first = not any(other.state == WAITING for other in self.jobs)
        self._set(job, WAITING, outcome)
        if is_first and self._front is None:  # otherwise, the person may be busy with another one
            await self.show(job)
        capture = await self._wait(job)
        if capture is not None:
            return capture
        job.in_vain = True
        if outcome in (BY_HAND, ELSEWHERE, LITTLE_TEXT, ARRIVES):
            return Capture(error="nobody told what to capture")
        return Capture(error=f"blocked: {outcome.removeprefix('The site refused the browser: ')}", blocked=True)

    async def _open(self, job: Job) -> Union[Capture, str]:
        """What the job's page shows, as the crawler would capture it, or else why it needs the person."""
        try:
            async with asyncio.timeout(self._page_timeout):
                tab = await self._new_tab(job)
                # The site may lead to a file at another address, but what the person opens may be any
                tab.wants_file = lambda path: not job.by_hand and (_leads_through(path, job) or not tab.used)
                failure = await tab.load(web_url(job.url), self._logger, navigation_timeout=30)
                if failure is not None:
                    return failure
                tab.wants_file = lambda path: not job.by_hand and _leads_through(path, job)
                for _ in range(3):
                    outcome = await self._read(job, tab, lambda view: _problem(view, job, tab))
                    if outcome != WENT_ON:
                        break
                    await tab.settle()
                return outcome
        except TimeoutError:
            return Capture(error=f"timed out after {self._page_timeout:.0f}s")
        except PlaywrightError as exc:
            return Capture(error=f"{type(exc).__name__}: {exc}".splitlines()[0])

    async def _wait(self, job: Job) -> Optional[Capture]:
        """Watch the job's tabs until one certainly shows the page, or the person tells which one to capture.

        Returns ``None`` if the person has done nothing in the window for too long.
        """
        watch, begun = _Watch(), time.monotonic()
        while self._patience is None or time.monotonic() - max(begun, self._last_help) < self._patience:
            try:
                capture = await self._receive(job, watch) or await self._attend(job, watch)
                if capture is not None:
                    return capture
            except (PlaywrightError, TimeoutError):  # a tab is loading, closed, busy, or shows a dialog
                pass
            await asyncio.sleep(LOOK_EVERY)
        return None

    async def _receive(self, job: Job, watch: _Watch) -> Optional[Capture]:
        """The file that the site is sending to one of a job's tabs, if it does."""
        for tab in job.held:
            if (file := tab.file) is not None:
                self._set(job, LOADING)
                capture = await asyncio.shield(file)  # which closes the tab at its end, and so ends this wait
                if capture.ok or capture.error != FILE_INCOMPLETE:
                    return capture
                if tab.file is file:  # otherwise, the person has tried again, and another one arrives
                    tab.file = None
                    if not tab.page.is_closed():
                        watch.notices[(await tab.document()).id] = PDF_INCOMPLETE
        return None

    async def _attend(self, job: Job, watch: _Watch) -> Optional[Capture]:
        """Look at a job's tabs once, and do what the person has asked for; returns the capture if there is one."""
        async with asyncio.timeout(LOAD_SECONDS):
            choice = await self._choose(job, watch)
        if choice is None:
            return None
        action, tab = choice
        if action == "open":
            await tab.page.evaluate(_HIDE_PANEL)
            await _ignore_errors(tab.page.goto(web_url(job.url), wait_until="commit", timeout=30_000))
            return None
        self._set(job, LOADING)
        outcome = await self._read(job, tab, lambda view: _doubt(view, job) if action == "take" else WENT_ON)
        if isinstance(outcome, Capture) and outcome.ok:
            return outcome
        if action == "take":  # what the tab has gone on to, if it has, may be the page
            watch.notices[watch.last.document.id] = (outcome if isinstance(outcome, str)
                                                     else f"Not captured: {outcome.error}")
        else:
            watch.notices[(await tab.document()).id] = outcome if isinstance(outcome, str) else PDF_GONE
        return None

    async def _choose(self, job: Job, watch: _Watch) -> Optional[Tuple[str, Tab]]:
        """What to do in which one of a job's tabs.

        That is to ``take`` the page without having been asked, or what the
        person has clicked in the panel: ``capture`` or ``open``.
        """
        if not job.tabs:
            return None
        tab = job.tabs[0]
        view, now = await self._look(job, tab), time.monotonic()
        is_settled = watch.last is not None and view.is_complete and view.stands_like(watch.last)
        if watch.last is None or view.document.id != watch.last.document.id:
            watch.since = now
        watch.last = view
        reason = watch.notices.get(view.document.id) or _doubt(view, job)
        if reason is None and (is_settled or now - watch.since > LOAD_SECONDS):
            return "take", tab
        self._set(job, WAITING, reason or ARRIVES)
        return await self._ask(job, tab, view, watch)

    async def _ask(self, job: Job, first: Tab, view: _View, watch: _Watch) -> Optional[Tuple[str, Tab]]:
        """Show the panel in the job's tabs, of which the first has this view.

        Returns what the person has clicked in it since, and in which tab.
        """
        page = "Page to capture: " + job.url.split("://", 1)[-1].removeprefix("www.")
        for tab in job.tabs:
            try:
                async with asyncio.timeout(2):
                    if tab is first:
                        message, hint = job.message, _HINTS.get(job.message, _HINT)
                        actions = [["capture", "Capture this tab", job.message in (BY_HAND, LITTLE_TEXT, WENT_ON)]]
                        if not _is_own(view, job):
                            actions.insert(0, ["open", "Open the cited page", job.message == ELSEWHERE])
                    else:
                        second = await self._look(job, tab)
                        # such as a window in which the person logs in, or one that is blank yet
                        if second.problem or second.asks_for_password or second.is_empty and not second.length:
                            await tab.page.evaluate(_HIDE_PANEL)
                            continue
                        message, hint = SECOND_TAB, _HINTS[SECOND_TAB]
                        if second.document.id in watch.notices:
                            message = watch.notices[second.document.id]
                            hint = _HINTS.get(message, "")
                        actions = [["capture", "Capture this tab", True]]
                    action = await tab.page.evaluate(_PANEL, {"page": page, "message": message, "hint": hint,
                                                              "actions": actions})
            except (PlaywrightError, TimeoutError):  # it is loading, or closed
                continue
            if action is not None:
                return action, tab
        return None

    async def _look(self, job: Job, tab: Tab) -> _View:
        """What a tab shows now."""
        document, shown = await tab.document(), await tab.page.evaluate(_LOOK)
        text, title = shown.pop("text"), shown.pop("title")
        finding = None if shown["is_pdf"] else find_in_page(text, job.url, shown["url"], title, document.status)
        is_empty = finding is not None and finding.kind == "empty"
        problem = finding.message if finding is not None and finding.needs_attention and not is_empty else None
        return _View(document=document, problem=problem, is_empty=is_empty, text=text, length=len(" ".join(text.split())),
                     is_touched=document.id in tab.touched, **shown)

    async def _read(self, job: Job, tab: Tab, doubt: Callable[[_View], Optional[str]]) -> Union[Capture, str]:
        """Capture what a tab shows, or return why not: it goes on meanwhile, or there is a ``doubt`` about it.

        If the person has asked for it, there is none.  But then the tab must
        still show what they saw when they clicked.  What they click while the
        tab is captured has no effect.
        """
        try:
            async with asyncio.timeout(self._page_timeout), tab.undisturbed():
                document = await tab.document()
                confirmed = await tab.page.evaluate(_HIDE_PANEL) == "capture"
                before = await self._look(job, tab)
                if not confirmed and (reason := doubt(before)) is not None:
                    return reason
                capture = await (tab.read_pdf() if before.is_pdf else tab.read(judge=not confirmed))
                after = await self._look(job, tab)
                if (document.id == before.document.id == after.document.id and after.still_shows(before)
                        and (confirmed or doubt(after) is None)):
                    job.confirmed = confirmed and capture.ok
                    return capture
        except TimeoutError:
            return f"The tab could not be captured within {self._page_timeout:.0f} seconds"
        except PlaywrightError as exc:
            if tab.page.is_closed():
                raise
            self._logger.info(f"Not captured: {job.url} ({exc})")
        return WENT_ON

    def _set(self, job: Job, state: str, message: str = "") -> None:
        if (job.state, job.message) != (state, message):
            job.state, job.message = state, message
            self._changed(job)

    async def _show_next(self) -> None:
        """Bring the next tab that waits for the person to the front."""
        waiting = next((job for job in self.jobs if job.state == WAITING), None)
        if waiting is not None:
            await self.show(waiting)

    # ------------------------------------------------------------------ the window

    async def _open_window(self) -> None:
        async with self._opening:
            if await self._is_open():
                return
            await self._close_window()
            self._playwright = await async_playwright().start()
            try:
                self._context = await self._launch()
                self._context.on("page", self._page_opened)
                self._browser = await self._context.browser.new_browser_cdp_session()
                # The person keeps what they download.  Otherwise, it would be deleted with the window
                await self._browser.send("Browser.setDownloadBehavior", {"behavior": "default"})
                self._browser.on("Target.targetCreated", self._target_created)
                self._browser.on("Target.targetDestroyed", self._target_destroyed)
                await self._browser.send("Target.setDiscoverTargets", {"discover": True})
                await _show_start_page(self._context.pages[0] if self._context.pages else await self._context.new_page())
            except BaseException:
                await self._close_window()
                raise

    async def _is_open(self) -> bool:
        """Whether the window is.  When the person closes it, its tabs are closed one after the other."""
        while (rest := self._last_left + 0.5 - time.monotonic()) > 0:
            await asyncio.sleep(rest)
        return self._context is not None and bool(self._context.pages)

    # The browser tells at once which tab has opened another one.  Playwright does so when the site has answered, and only
    # if the former is still open then
    def _target_created(self, event: dict) -> None:
        target, opener = event["targetInfo"]["targetId"], event["targetInfo"].get("openerId")
        self._targets.add(target)
        for job in self.jobs:
            if opener in job.targets:
                job.targets.append(target)

    def _target_destroyed(self, event: dict) -> None:
        target = event["targetId"]
        self._targets.discard(target)
        for job in self.jobs:
            if target in job.targets:
                job.targets.remove(target)
                if target not in self._closing:
                    self._last_left = time.monotonic()
                self._closing.discard(target)
                if target == job.own:
                    job.left.set()
                if not job.targets:
                    job.closed.set()

    async def _page_opened(self, page: Page) -> None:
        """Take over a new tab: the one that a job has asked for, or one that was opened from there, as by “View PDF”."""
        try:
            tab = Tab(page, await page.context.new_cdp_session(page))
            target = await tab.target()
            tab.close = lambda: self._close_tab(page, target)
            job = next((job for job in self.jobs if target in job.targets), None)
            if job is not None and job.over:
                await tab.close()
            elif job is None or target == job.own:  # the browser may not have told the job yet which one it gets
                opened = self._opened.setdefault(target, asyncio.get_running_loop().create_future())
                if not opened.done():
                    opened.set_result(tab)
            else:
                # While the person makes their way to the page, they may open other files
                tab.wants_file = lambda path: not job.by_hand and _leads_through(path, job)
                await tab.watch_documents()
                await tab.watch_input()
                self._hold(job, tab)
        except PlaywrightError:  # it is closed already
            pass

    async def _launch(self) -> BrowserContext:
        for channel in self._channels:
            directory = profile_dir() / channel
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not (preferences := directory / "Default" / "Preferences").exists():
                preferences.parent.mkdir(mode=0o700, exist_ok=True)
                preferences.write_text(json.dumps(_PREFERENCES), encoding="utf-8")
            try:
                return await self._playwright.chromium.launch_persistent_context(
                    str(directory), channel=channel, headless=self._headless, no_viewport=True,
                    chromium_sandbox=channel == "chrome" or sys.platform != "linux",
                    handle_sigint=False,  # after Ctrl+C, close() closes the window
                    args=["--accept-lang=en-US,en", "--hide-crash-restore-bubble",
                          f"--window-size={WINDOW['width']},{WINDOW['height'] + 100}"])
            except PlaywrightError as exc:
                message = exc.message
                if "is not found at" in message or "Executable doesn't exist" in message:  # not installed
                    continue
                if "ProcessSingleton" in message or "existing browser session" in message:
                    raise WindowError("The window for captures is already open, in another command or app of "
                                      "Mind2Web 2. Close it there first.") from exc
                if "DISPLAY" in message or "Missing X server" in message:
                    raise WindowError("This computer has no display to open a window on. Copy the answers and the "
                                      "cache to a computer that has one, and capture the pages there.") from exc
                reason = message.splitlines()[0].removeprefix("BrowserType.launch_persistent_context: ")
                raise WindowError(f"The browser window could not be opened: {reason}") from exc
        raise WindowError(f"No browser is installed. Install Google Chrome, or run: {INSTALL_BROWSER}")

    async def _new_tab(self, job: Job) -> Tab:
        """Open the job's tab in the background, so that the one the person works in stays in front.

        Raises ``CancelledError`` if the person has closed the window, or closes the tab at once.
        """
        if not await self._is_open():
            raise asyncio.CancelledError
        context = self._context
        try:
            created = await self._browser.send("Target.createTarget", {"url": "about:blank", "background": True})
        except PlaywrightError:
            if context.pages:
                raise
            raise asyncio.CancelledError from None
        job.own = created["targetId"]
        job.targets.append(job.own)
        context.once("close", lambda _: job.closed.set())  # the browser has ended, which it does not tell of its tabs
        opened = self._opened.setdefault(job.own, asyncio.get_running_loop().create_future())
        try:
            async with asyncio.timeout(10):
                tab = await _unless(job.closed, opened)
                if tab is None:
                    raise asyncio.CancelledError
                self._hold(job, tab)
                await tab.watch_documents()
                await tab.watch_input()
                return tab
        except TimeoutError:
            if job.own not in self._targets:  # it was closed before the job knew its ID
                raise asyncio.CancelledError from None
            raise WindowError("The browser did not open a tab") from None
        finally:
            self._opened.pop(job.own, None)

    async def _close_tab(self, page: Page, target: str) -> None:
        """Close a tab, but not the window with it: only the person closes that, to leave out what is not over."""
        async with self._closing_tab:
            if page.is_closed():
                return
            if page.context.pages == [page]:  # the person has closed the start page
                await _show_start_page(await page.context.new_page())
            self._closing.add(target)
            await page.close()

    def _close_after_the_last(self) -> None:
        """Close the window soon if every page is over, unless more follow."""
        if all(job.over for job in self.jobs):
            asyncio.ensure_future(self._close_when_idle())

    async def _close_when_idle(self) -> None:
        await asyncio.sleep(1)
        async with self._opening:
            if all(job.over for job in self.jobs):
                await self._close_window()

    async def _close_window(self) -> None:
        context, playwright = self._context, self._playwright
        self._context = self._playwright = self._browser = self._front = None
        for known in (self._targets, self._opened, self._closing):
            known.clear()
        for close in ((context.close if context else None), (playwright.stop if playwright else None)):
            if close is not None:
                try:
                    await asyncio.wait_for(close(), 15)
                except Exception:
                    pass


def profile_dir() -> Path:
    """The directory of the window's browser profiles, which hold the cookies of the sites visited in it."""
    return Path(os.environ.get(PROFILE_VARIABLE) or Path.home() / ".mind2web2" / "browser")


def _site(url: str) -> str:
    return urlsplit(url).netloc.lower().removeprefix("www.")


def _leads_through(path: Tuple[str, ...], job: Job) -> bool:
    """Whether the URL of the job's page is among those that led to a document."""
    return page_key(job.url) in map(page_key, path)


def _is_own(view: _View, job: Job) -> bool:
    """Whether a tab shows what the site has at the address of the job's page, which may be a redirect."""
    if page_key(view.url) == page_key(job.url):
        return True
    # What the person clicks may lead on without a new document or address, such as from a login to the start page
    return _leads_through(view.document.path, job) and not view.is_touched


def _doubt(view: _View, job: Job) -> Optional[str]:
    """Why only the person can tell whether a waiting tab shows the job's page, or ``None`` if there is no doubt.

    Little text always leaves a doubt, since the steps of a login and of a bot
    check have little, and their wording differs from site to site.
    """
    if job.by_hand:
        return BY_HAND
    if view.problem is not None:
        return view.problem
    if view.asks_for_password:
        return LOGIN
    if view.is_pdf or not _is_own(view, job):  # the page's own PDF would have been captured when it arrived
        return ELSEWHERE
    if view.length < SHORT_PAGE_CHARS:
        status = view.document.status or 200
        return LITTLE_TEXT if status < 400 else f"The site answered with HTTP {status}"
    return None


def _problem(view: _View, job: Job, tab: Tab) -> Optional[str]:
    """Why a page that has just been opened needs the person, or ``None`` if it can be captured as by the crawler."""
    if job.by_hand:
        return BY_HAND
    if view.problem is not None:
        return view.problem
    if view.asks_for_password and view.length < SHORT_PAGE_CHARS:
        return LOGIN
    # The person sees the page before it has loaded, and may be quick to pass a check, or to lead the tab somewhere
    if view.is_empty or tab.used or not view.document.path:
        return _doubt(view, job)
    return None


async def _unless(event: asyncio.Event, steps: Awaitable[Any]) -> Any:
    """What ``steps`` return, or ``None`` if the event comes first, or is the reason why they return a failure."""
    doing, waiting = asyncio.ensure_future(steps), asyncio.ensure_future(event.wait())
    try:
        await asyncio.wait([doing, waiting], return_when=asyncio.FIRST_COMPLETED)
        if not doing.done():
            return None
        outcome = doing.result()
        if isinstance(outcome, Capture) and not outcome.ok:  # the browser tells of the reason after what fails for it
            await asyncio.wait([waiting], timeout=0.5)
            return None if event.is_set() else outcome
        return outcome
    finally:
        doing.cancel()
        waiting.cancel()
        await asyncio.gather(doing, waiting, return_exceptions=True)


async def _show_start_page(page: Page) -> None:
    await page.set_content(_START_PAGE.format(profile=escape(str(profile_dir()))))


async def _ignore_errors(action: Awaitable) -> None:
    """Do something with a page that may be closed meanwhile, or led somewhere else."""
    try:
        await action
    except PlaywrightError:
        pass
