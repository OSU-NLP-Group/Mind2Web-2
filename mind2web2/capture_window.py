"""Captures pages in a visible browser window, in which a person can help where a site asks for one.

:class:`CaptureWindow` opens each page in a tab.  A page that shows its content
is captured at once, as the crawler does it, and its tab is closed.  Where a
site asks for a person, with a CAPTCHA or a login, the tab stays open until the
person has helped.  The page is then captured, but only if the tab shows what
the site has at the page's URL: a login may lead to other pages, such as the
site's start page, and what they show must not be stored for the cited one.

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
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import urlsplit

from patchright.async_api import BrowserContext, CDPSession, Page, Playwright, async_playwright
from patchright.async_api import Error as PlaywrightError

from .review import find_in_page
from .utils.page_info_retrieval import INSTALL_BROWSER, WINDOW, Capture, Tab
from .utils.url_tools import page_key, web_url

PROFILE_VARIABLE = "MIND2WEB2_BROWSER_PROFILE"

MAX_LOADING = 4
"""How many pages may load at once."""
MAX_TABS = 8
"""How many tabs may be open at once, those that wait for a person included."""
MAX_REOPENED = 3
"""How many times a page is opened again by itself, because the site showed another one after its check."""

# The states of a job
QUEUED = "queued"
LOADING = "loading"
WAITING = "waiting"  # for a person
STORED = "stored"
FAILED = "failed"
SKIPPED = "skipped"
OVER = (STORED, FAILED, SKIPPED)

# No password manager: a browser that a program starts keeps passwords without real encryption, and its warning about a
# password that is known to attackers covers the page
_PREFERENCES = {"credentials_enable_service": False,
                "profile": {"password_manager_enabled": False, "password_manager_leak_detection": False}}

_START_PAGE = """<!doctype html><title>Mind2Web 2</title>
<style>:root {{ color-scheme: light dark }} body {{ font: 17px/1.5 system-ui; max-width: 34em; margin: 12vh auto; padding: 0 1.5em }}
h1 {{ font-size: 1.5em; line-height: 1.25 }}</style>
<h1>Mind2Web 2 captures pages in this window</h1>
<p>A page that shows its content is captured by itself, and its tab closes.</p>
<p>A tab that stays open needs you: pass the site’s check, or log in. The page is then captured by itself.</p>
<p>If a site shows another page after the login, open the cited one again in the same tab.</p>
<p>What you do here is kept in a profile of its own, apart from your other browser windows: {profile}</p>"""


class WindowError(Exception):
    """The browser window could not be opened."""


@dataclass(eq=False)
class Job:
    """A page to capture in the window.

    ``by_hand`` leaves it to the person when to capture the page, for a page
    whose content is not what it should be although nothing seems wrong with it.
    ``owner`` is whatever the caller needs to know the job by.
    ``message`` says what a ``waiting`` job waits for, or why it ``failed``, and
    ``elsewhere`` that the tab of a waiting job shows another page than its own.
    """

    url: str
    by_hand: bool = False
    owner: Any = None
    state: str = QUEUED
    message: str = ""
    elsewhere: bool = False
    confirmed: bool = False  # the person wants what the tab shows now
    again: bool = False  # the person wants the page to be opened again
    asked: asyncio.Event = field(default_factory=asyncio.Event)  # the person has asked for one of the two
    captured: bool = False  # so that it is only to be stored, and too late to leave it out
    tab: Optional[Tab] = None
    run: Optional[asyncio.Task] = None  # none until the window is open
    logins: Set[str] = field(default_factory=set)  # the IDs of the documents in the tab that asked to log in
    reopened: int = 0

    @property
    def over(self) -> bool:
        return self.state in OVER


class CaptureWindow:
    """A browser window, opened when there is a page to capture and closed after the last one.

    ``store(job, capture)`` keeps what was captured, or records why that failed,
    and ``changed(job)`` is called whenever a job changes its state.
    A job that has waited for ``patience`` seconds fails; ``None`` waits forever.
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
        self._in_front: Optional[Job] = None

    # ------------------------------------------------------------------ what a caller asks for

    async def add(self, jobs: Iterable[Job]) -> None:
        """Capture more pages, those of one site after its first one, so that a check needs to be passed only once.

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

    def confirm(self, job: Job) -> None:
        """Capture what the tab of a waiting job shows now, whatever it is."""
        if job.state == WAITING:
            job.confirmed = True
            job.asked.set()

    async def show(self, job: Job) -> None:
        """Bring the job's tab to the front."""
        if job.tab is not None and not job.over:
            self._in_front = job
            await _ignore_closed(job.tab.page.bring_to_front())

    async def reopen(self, job: Job) -> None:
        """Open the page of a waiting job again, whose tab shows another one, as after a login."""
        if job.state == WAITING:
            job.again = True
            job.asked.set()
            await self.show(job)

    async def skip(self, jobs: Iterable[Job]) -> None:
        """Leave out pages that are not over; one that has been captured is still stored."""
        jobs = [job for job in jobs if not job.over]
        for job in jobs:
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
            if self._in_front is job:
                self._in_front = None
                await self._show_next()
            self._close_after_the_last()

    async def _capture(self, job: Job) -> Capture:
        """What the job's tab shows; raises ``CancelledError`` if the person closes the tab, or the window."""
        async with self._loading:
            self._set(job, LOADING)
            job.tab = await self._new_tab()
        tab, page = job.tab, job.tab.page
        closed = asyncio.get_running_loop().create_future()
        page.on("close", lambda *_: closed.done() or closed.set_result(None))
        steps = asyncio.ensure_future(tab.page_or_file(self._steps(job)))
        steps.add_done_callback(lambda task: task.cancelled() or task.exception())  # so that asyncio reports no error
        try:
            await asyncio.wait([steps, closed], return_when=asyncio.FIRST_COMPLETED)
            if not page.is_closed():
                return steps.result()
            if tab.file is None:
                raise asyncio.CancelledError
            return await tab.file  # the tab closes once a PDF has been read
        except TimeoutError:
            return Capture(error=f"timed out after {self._page_timeout:.0f}s")
        except PlaywrightError as exc:
            if page.is_closed():
                raise asyncio.CancelledError from None
            return Capture(error=f"{type(exc).__name__}: {exc}".splitlines()[0])
        finally:
            steps.cancel()
            await _ignore_closed(tab.close())

    async def _steps(self, job: Job) -> Capture:
        """What happens in the tab until the page can be captured."""
        tab = job.tab
        while True:
            job.elsewhere = False
            tab.wants_file = lambda path: True
            async with self._loading, asyncio.timeout(self._page_timeout):
                failure = await tab.load(web_url(job.url), self._logger, navigation_timeout=30)
            if failure is not None:
                return failure
            tab.wants_file = lambda path: _leads_through(path, job)  # none of those that the person opens on their way
            reason = "Open what the page should show" if job.by_hand else await self._look(job)
            if reason is None:
                break
            self._set(job, WAITING, reason)
            await self._show_next()
            try:
                async with asyncio.timeout(self._patience):
                    shows_the_page = await self._person(job)
            except TimeoutError:
                return Capture(error=f"blocked: {reason.removeprefix('The site refused the browser: ')}", blocked=True)
            self._set(job, LOADING)
            if shows_the_page:
                break
            job.reopened += 1
        async with self._loading, asyncio.timeout(self._page_timeout):
            if job.confirmed and await tab.shows_pdf():
                tab.wants_file = lambda path: True
                await tab.page.reload()  # so that the site sends the file once more, which is read this time
            return await tab.read(judge=not job.confirmed)

    async def _person(self, job: Job) -> bool:
        """Wait until the tab shows the content of the job's page, or the person confirms what it shows.

        Returns whether that is so, or else the page is to be opened again: the
        person asks for that, or the site showed another page after its check.
        After a login, only the person can tell, since it may take more steps.
        """
        job.again = False
        while not job.confirmed and not job.again:
            if not job.by_hand:
                reason = await self._reason_to_wait(job)
                unasked = job.elsewhere and not job.logins and job.reopened < MAX_REOPENED
                if reason is None or unasked:
                    await job.tab.settle()  # the content loads, or the site goes on to it by itself
                    reason = await self._reason_to_wait(job)
                    if reason is None or unasked and job.elsewhere:
                        return reason is None
                if reason != job.message:
                    self._set(job, WAITING, reason)
            try:
                await asyncio.wait_for(job.asked.wait(), 1)
            except TimeoutError:
                pass
            job.asked.clear()
        return job.confirmed

    async def _reason_to_wait(self, job: Job) -> Optional[str]:
        """Why the tab needs the person, or ``None`` if it shows the content of the job's page."""
        reason, tab = await self._look(job), job.tab
        try:
            document = await tab.document()
            job.elsewhere = reason is None and page_key(tab.page.url) != page_key(job.url) and (
                document.id in job.logins or not _leads_through(document.path, job))
            if job.elsewhere:
                return "The tab shows another page than the cited one"
            if reason is None and job.logins and await tab.asks_for_password():
                return "The site asks to log in"
            return reason
        except PlaywrightError:
            if tab.page.is_closed():
                raise
            return job.message

    async def _look(self, job: Job) -> Optional[str]:
        """What seems to be wrong with the page that the tab shows, whichever it is, or ``None``."""
        tab = job.tab
        try:
            if await tab.shows_pdf():
                return None  # that of another page: the job's own would have been captured
            title, text = await tab.shown()
            document = await tab.document()
        except PlaywrightError:
            if tab.page.is_closed():
                raise
            return job.message or "The page is loading"
        finding = find_in_page(text, job.url, tab.page.url, title, document.status)
        if finding is None or not finding.needs_attention:
            return None
        if finding.kind == "login":
            job.logins.add(document.id)
        return finding.message

    def _set(self, job: Job, state: str, message: str = "") -> None:
        job.state, job.message = state, message
        self._changed(job)

    async def _show_next(self) -> None:
        """Bring the next tab that waits for the person to the front, unless they are at one."""
        if self._in_front is None:
            waiting = next((job for job in self.jobs if job.state == WAITING), None)
            if waiting is not None:
                await self.show(waiting)

    # ------------------------------------------------------------------ the window

    async def _open_window(self) -> None:
        async with self._opening:
            if self._context is not None and self._context.pages:
                return
            await self._close_window()
            self._playwright = await async_playwright().start()
            try:
                self._context = await self._launch()
                self._browser = await self._context.browser.new_browser_cdp_session()
                await _show_start_page(self._context.pages[0] if self._context.pages else await self._context.new_page())
            except BaseException:
                await self._close_window()
                raise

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

    async def _new_tab(self) -> Tab:
        """A tab in the background, so that the one the person works in stays in front.

        Raises ``CancelledError`` if the person has closed the window.
        """
        context = self._context
        if context is None or not context.pages:
            raise asyncio.CancelledError
        others = set(context.pages)
        try:
            target = await self._browser.send("Target.createTarget", {"url": "about:blank", "background": True})
        except PlaywrightError:
            if context.pages:
                raise
            raise asyncio.CancelledError from None
        end = time.monotonic() + 10
        while time.monotonic() < end:
            for page in set(context.pages) - others:  # one of another job, or one that a site opened, may be new too
                others.add(page)
                try:
                    tab = Tab(page, await context.new_cdp_session(page))
                    if await tab.target() == target["targetId"]:
                        tab.close = lambda: self._close_tab(tab.page)
                        await tab.watch_documents()
                        return tab
                except PlaywrightError:
                    if not page.is_closed():
                        raise
            await asyncio.sleep(0.02)
        raise WindowError("The browser did not open a tab")

    async def _close_tab(self, page: Page) -> None:
        """Close a tab, but not the window with it: only the person closes that, to leave out what is not over."""
        async with self._closing_tab:
            if page.context.pages == [page]:  # the person has closed the start page
                await _show_start_page(await page.context.new_page())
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
        self._context = self._playwright = self._browser = None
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


async def _show_start_page(page: Page) -> None:
    await page.set_content(_START_PAGE.format(profile=escape(str(profile_dir()))))


async def _ignore_closed(action: Awaitable) -> None:
    """Do something with a page that the person may have closed meanwhile."""
    try:
        await action
    except PlaywrightError:
        pass
