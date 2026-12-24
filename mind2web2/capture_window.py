"""Captures pages in a visible browser window, in which a person can help where a site asks for one.

:class:`CaptureWindow` opens each page in a tab.  A page that shows its content
is captured at once, as the crawler does it, and its tab is closed.  Where a
site asks for a person, with a CAPTCHA or a login, the tab stays open, and the
page is captured as soon as the person has helped.

The window is Google Chrome if it is installed, and otherwise the crawler's
Chromium, with a profile of its own that is kept.  So a check that a person has
passed and a login also count for the pages that follow, today and later.
"""
from __future__ import annotations

import asyncio
import os
import sys
from dataclasses import dataclass, field
from html import escape
from logging import Logger
from pathlib import Path
from typing import Awaitable, Callable, Dict, Iterable, List, Optional
from urllib.parse import urlsplit

from patchright.async_api import BrowserContext, Playwright, async_playwright
from patchright.async_api import Error as PlaywrightError

from .review import find_in_page
from .utils.page_info_retrieval import INSTALL_BROWSER, WINDOW, Capture, Tab
from .utils.url_tools import web_url

PROFILE_VARIABLE = "MIND2WEB2_BROWSER_PROFILE"

MAX_LOADING = 4
"""How many pages may load at once."""
MAX_TABS = 8
"""How many tabs may be open at once, those that wait for a person included."""

# The states of a job
QUEUED = "queued"
LOADING = "loading"
WAITING = "waiting"  # for a person
STORED = "stored"
FAILED = "failed"
SKIPPED = "skipped"
OVER = (STORED, FAILED, SKIPPED)

_START_PAGE = """<!doctype html><title>Mind2Web 2</title>
<style>:root {{ color-scheme: light dark }} body {{ font: 17px/1.5 system-ui; max-width: 34em; margin: 12vh auto; padding: 0 1.5em }}
h1 {{ font-size: 1.5em; line-height: 1.25 }}</style>
<h1>Mind2Web 2 captures pages in this window</h1>
<p>A page that shows its content is captured by itself, and its tab closes.</p>
<p>A tab that stays open needs you: pass the site’s check, or log in. The page is then captured by itself.</p>
<p>What you do here is kept in a profile of its own, apart from your other browser windows: {profile}</p>"""


class WindowError(Exception):
    """The browser window could not be opened."""


@dataclass(eq=False)
class Job:
    """A page to capture in the window.

    ``by_hand`` leaves it to the person when to capture the page, for a page
    whose content is not what it should be although nothing seems wrong with it.
    ``message`` says what a ``waiting`` job waits for, or why it ``failed``.
    """

    task_id: str
    url: str
    by_hand: bool = False
    state: str = QUEUED
    message: str = ""
    confirmed: asyncio.Event = field(default_factory=asyncio.Event)  # the person wants what the tab shows now
    tab: Optional[Tab] = None
    run: Optional[asyncio.Task] = None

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
        self._opening = asyncio.Lock()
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
        await self._open_window()
        if all(job.over for job in self.jobs):
            self.jobs.clear()
            self._sites.clear()
        self.jobs += jobs
        for job in jobs:
            site = _site(job.url)
            first = site not in self._sites
            over = self._sites.setdefault(site, asyncio.Event())
            job.run = asyncio.ensure_future(self._run(job, over, first))
            self._changed(job)

    def confirm(self, job: Job) -> None:
        """Capture what the job's tab shows now, whatever it is."""
        job.confirmed.set()

    async def show(self, job: Job) -> None:
        """Bring the job's tab to the front."""
        if job.tab is not None and not job.over:
            self._in_front = job
            await _ignore_closed(job.tab.page.bring_to_front())

    async def skip(self, jobs: Iterable[Job]) -> None:
        """Leave out pages that are not over."""
        runs = [job.run for job in jobs if job.run is not None and not job.over]
        for run in runs:
            run.cancel()
        await asyncio.gather(*runs, return_exceptions=True)

    async def finish(self) -> None:
        """Wait until every page is over."""
        while running := [job.run for job in self.jobs if not job.run.done()]:
            await asyncio.wait(running)

    async def close(self) -> None:
        """Leave out what is not over, and close the window."""
        await self.skip(self.jobs)
        async with self._opening:
            await self._close_window()

    # ------------------------------------------------------------------ a page

    async def _run(self, job: Job, site_over: asyncio.Event, first: bool) -> None:
        try:
            if not first:
                await site_over.wait()
            async with self._tabs:
                capture = await self._capture(job)
            await self._store(job, capture)
            self._set(job, STORED if capture.ok else FAILED, capture.error or "")
        except asyncio.CancelledError:
            self._set(job, SKIPPED)
        except Exception as exc:
            self._logger.error(f"Error capturing {job.url}", exc_info=True)
            self._set(job, FAILED, f"{type(exc).__name__}: {exc}".splitlines()[0])
        finally:
            if first:
                site_over.set()
            if self._in_front is job:
                self._in_front = None
                await self._show_next()
            if all(other.over for other in self.jobs):
                asyncio.ensure_future(self._close_when_idle())

    async def _capture(self, job: Job) -> Capture:
        async with self._loading:
            self._set(job, LOADING)
            try:
                job.tab = await self._new_tab()
            except PlaywrightError:
                raise asyncio.CancelledError from None  # the person has closed the window
        tab, page = job.tab, job.tab.page
        closed = asyncio.get_running_loop().create_future()
        page.on("close", lambda *_: closed.done() or closed.set_result(None))
        capturing = asyncio.ensure_future(tab.page_or_file(self._steps(job)))
        try:
            await asyncio.wait([capturing, closed], return_when=asyncio.FIRST_COMPLETED)
            if closed.done():  # by the person, or after a PDF has been read
                await asyncio.wait([capturing], timeout=5)
            if capturing.done():
                try:
                    return capturing.result()
                except PlaywrightError as exc:
                    if not page.is_closed():
                        return Capture(error=f"{type(exc).__name__}: {exc}".splitlines()[0])
            raise asyncio.CancelledError
        except TimeoutError:
            return Capture(error=f"timed out after {self._page_timeout:.0f}s")
        finally:
            capturing.cancel()
            await _ignore_closed(page.close())

    async def _steps(self, job: Job) -> Capture:
        """What happens in the tab until the page can be captured."""
        tab = job.tab
        async with self._loading, asyncio.timeout(self._page_timeout):
            failure = await tab.load(web_url(job.url), self._logger, navigation_timeout=30)
        if failure is not None:
            return failure
        landed = tab.page.url
        reason = "Open what the page should show" if job.by_hand else await self._reason_to_wait(job, landed)
        if reason is not None:
            self._set(job, WAITING, reason)
            await self._show_next()
            try:
                async with asyncio.timeout(self._patience):
                    await self._person(job, landed)
            except TimeoutError:
                return Capture(error=f"blocked: {reason.removeprefix('The site refused the browser: ')}", blocked=True,
                               status=tab.status)
            self._set(job, LOADING)
        async with self._loading, asyncio.timeout(self._page_timeout):
            return await tab.read(judge=not job.confirmed.is_set())

    async def _person(self, job: Job, landed: str) -> None:
        """Wait until the person has confirmed the page, or has made it show its content."""
        while not job.confirmed.is_set():
            try:
                await asyncio.wait_for(job.confirmed.wait(), 1)
            except TimeoutError:
                if not job.by_hand and await self._reason_to_wait(job, landed) is None:
                    await job.tab.settle()  # the check is passed, and the content loads
                    if await self._reason_to_wait(job, landed) is None:
                        return

    async def _reason_to_wait(self, job: Job, landed: str) -> Optional[str]:
        """Why the page needs the person, or ``None`` if it shows its content; it ``landed`` there after redirects."""
        tab = job.tab
        try:
            title, text = await tab.shown()
        except PlaywrightError:
            if tab.page.is_closed():
                raise
            return job.message or "The page is loading"
        url = tab.page.url
        if not (_same_site(url, job.url) or _same_site(url, landed)):  # where the person logs in, for example
            return "The tab shows another site"
        finding = find_in_page(text, job.url, url, title, tab.status)
        return finding.message if finding is not None and finding.needs_attention else None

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
                start = self._context.pages[0] if self._context.pages else await self._context.new_page()
                await start.set_content(_START_PAGE.format(profile=escape(str(profile_dir()))))
            except BaseException:
                await self._close_window()
                raise

    async def _launch(self) -> BrowserContext:
        for channel in self._channels:
            directory = profile_dir() / channel
            directory.mkdir(parents=True, exist_ok=True)
            try:
                return await self._playwright.chromium.launch_persistent_context(
                    str(directory), channel=channel, headless=self._headless, no_viewport=True, ignore_https_errors=True,
                    chromium_sandbox=channel == "chrome" or sys.platform != "linux",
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
        """A tab in the background, so that the one the person works in stays in front."""
        context = self._context
        others = set(context.pages)
        if not others:
            raise PlaywrightError("the window is closed")
        cdp = await context.new_cdp_session(next(iter(others)))
        created = (await cdp.send("Target.createTarget", {"url": "about:blank", "background": True}))["targetId"]
        await cdp.detach()
        async with asyncio.timeout(10):
            while True:
                for page in set(context.pages) - others:  # one of another job, or one that a site opened, may be new too
                    tab = Tab(page, await context.new_cdp_session(page))
                    if await tab.target() == created:
                        await tab.watch_documents()
                        return tab
                    others.add(page)
                await asyncio.sleep(0.02)

    async def _close_when_idle(self) -> None:
        """Close the window unless more pages follow."""
        await asyncio.sleep(1)
        async with self._opening:
            if all(job.over for job in self.jobs):
                await self._close_window()

    async def _close_window(self) -> None:
        context, playwright = self._context, self._playwright
        self._context = self._playwright = None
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


def _same_site(url: str, other: str) -> bool:
    """Whether the host of one URL is that of the other, or below it."""
    a, b = f".{_site(url)}", f".{_site(other)}"
    return a.endswith(b) or b.endswith(a)


async def _ignore_closed(action: Awaitable) -> None:
    """Do something with a page that the person may have closed meanwhile."""
    try:
        await action
    except PlaywrightError:
        pass
