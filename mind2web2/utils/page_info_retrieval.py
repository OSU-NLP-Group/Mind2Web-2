"""Browser capture of web pages with patchright.

:class:`BatchBrowserManager` shares a Chromium browser between concurrent
captures.  :meth:`BatchBrowserManager.capture` opens a URL and returns a
:class:`Capture`: the page's text and a screenshot of it, or the file if the
URL serves a PDF, or the reason why the capture failed.
"""
from __future__ import annotations

import asyncio
import base64
import io
import re
import sys
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from logging import Logger
from typing import Any, AsyncIterator, Awaitable, Callable, Coroutine, Dict, List, NamedTuple, Optional, Set, Tuple, Union

import html2text
from PIL import Image
from patchright.async_api import Browser, BrowserContext, CDPSession, Page, Playwright, async_playwright
from patchright.async_api import Error as PlaywrightError
from patchright.async_api import TimeoutError as PlaywrightTimeoutError

from .pdf import is_pdf

INSTALL_BROWSER = "uv run patchright install --no-shell chromium"

WINDOW = {"width": 1100, "height": 750}
"""Size of the browser window, in CSS pixels."""
MAX_HEIGHT = 16_000
"""How much of a page its screenshot shows, in pixels from the top."""
PIECE_HEIGHT = 8_000
"""Height of the pieces in which a screenshot is taken.  In a taller one, Chromium shows the top of the page
again from 8,192 or 16,384 pixels on, depending on the graphics hardware."""
MAX_PDF_BYTES = 100 * 2 ** 20
PART_BYTES = 2 ** 16
"""In parts of which size a file is read."""
PART_SECONDS = 30
"""How long each part of a file may take to arrive."""
FILE_INCOMPLETE = "the file did not arrive completely"
TAB_CRASHED = "the tab crashed"
LOAD_SECONDS = 10
"""How long a page whose HTML has been read may take to load the rest, such as images and advertisements."""
TEXT_SECONDS = 5
"""How long a page that shows hardly any text may take to show more."""
FETCH_SECONDS = 5
"""How long a page that has loaded may take to fetch what it shows, as web apps do."""
QUIET_SECONDS = 0.5
"""For how long a page must have fetched nothing before it counts as complete."""
FETCHES = frozenset({"Document", "Stylesheet", "Script", "XHR", "Fetch"})
"""The kinds of request by which a page gets what it shows.  The others may stay open as long as the page does:
media, event streams, sockets."""
IMAGE_SECONDS = 3
"""How long the images of a page may take to appear after it has been scrolled through."""

BLOCK_STATUSES = frozenset({401, 403, 407, 999})
"""HTTP statuses of a refusal rather than content (999 is LinkedIn's)."""
REFUSAL_ERRORS = ("net::ERR_HTTP2_PROTOCOL_ERROR",)
"""Network errors that are a site's refusal rather than an outage.  With this one, a bot defense breaks off the
connection of a browser that it does not accept, or that asks for several pages at once (Akamai's, at bestbuy.com)."""
SHORT_PAGE_CHARS = 3000
"""Only pages with less text than this (in characters) can be judged a refusal or an error page."""
# Page titles of bot checks and access-denied pages (Cloudflare, Akamai, Imperva, PerimeterX, ...)
_BLOCK_TITLE = re.compile(
    r"^\s*(just a moment|(checking|verifying) your browser|attention required|access denied|"
    r"access to this page has been denied|pardon our interruption|verify you are (a )?human|"
    r"are you a robot|robot or human|reddit - prove your humanity)", re.IGNORECASE)
# Wording of bot checks and access-denied pages
_BLOCK_TEXT = re.compile(
    r"(verify|confirm) (that )?you are (a )?human|are you a robot|(you are|you're) not a robot|"
    r"unusual traffic from your computer|enable javascript and cookies to continue|"
    r"you have been blocked|request unsuccessful\. incapsula|complete the (security )?check|"
    r"automated access to amazon data", re.IGNORECASE)
# JavaScript bot checks that a real browser usually passes by itself within seconds
_JS_CHALLENGE_TITLE = re.compile(r"just a moment|(checking|verifying) your browser", re.IGNORECASE)
CHALLENGE_SECONDS = 15

MAX_ISOLATED_PAGES = 3
"""How many pages may be open at once in a browser in which each site has a process of its own."""

# These run in the page.  They return at once, since timers do not run in a page that may not run scripts.
# Scrolls to a position, and returns the height in view, the height there is to scroll through, and the height of a
# window that shows all of it: a page that scrolls inside one of its elements, as web apps do, needs a taller window.
_SCROLL_TO = """(top) => {
    const page = document.scrollingElement || document.documentElement;
    let scrolling = page;
    if (page.scrollHeight <= innerHeight) {
        for (const element of document.querySelectorAll('*')) {
            if (element.clientWidth > innerWidth / 2 && element.clientHeight > innerHeight / 2
                && element.scrollHeight - element.clientHeight > scrolling.scrollHeight - scrolling.clientHeight
                && /auto|scroll/.test(getComputedStyle(element).overflowY)) scrolling = element;
        }
    }
    scrolling.scrollTo({top, behavior: 'instant'});
    const total = scrolling.scrollHeight;
    if (scrolling === page) return {inView: innerHeight, total, window: innerHeight};
    return {inView: scrolling.clientHeight, total, window: innerHeight + total - scrolling.clientHeight};
}"""
_HAS_TEXT = "() => document.contentType === 'application/pdf' || (document.body?.innerText || '').length > 200"
_IMAGES_LOADED = """(maxHeight) => [...document.images].every((image) =>
    image.complete || !image.getClientRects().length || image.getBoundingClientRect().top > maxHeight)"""
# Tells what somebody does in the page, except in its frames, such as that of a CAPTCHA: the page loses the focus to them.
# What happens before somebody listens is kept
_TELL_OF_INPUT = """(() => {
    if (self !== top) return;
    const on = (kind, options, act) => addEventListener(kind, (event) => { if (event.isTrusted) act(); }, options);
    for (const kind of ['pointerdown', 'keydown', 'click']) on(kind, {capture: true, passive: true}, () => tell('input'));
    on('blur', {}, () => tell('frame'));
    let moved = 0;
    on('pointermove', {capture: true, passive: true}, () => {
        if (Date.now() - moved > 500) { moved = Date.now(); tell('move'); }
    });
    globalThis.untold = [];
    globalThis.tell = (kind) => untold.push(kind);
})()"""
# The page's HTML, including the shadow roots of its elements, which outerHTML leaves out
_PAGE_HTML = """() => {
    const shadowRoots = [];
    const collect = (root) => {
        for (const element of root.querySelectorAll('*')) {
            if (element.shadowRoot) {
                shadowRoots.push(element.shadowRoot);
                collect(element.shadowRoot);
            }
        }
    };
    collect(document);
    return document.documentElement.getHTML({shadowRoots});
}"""


def html_to_markdown(html: str) -> str:
    """Convert HTML to Markdown."""
    h = html2text.HTML2Text()
    h.ignore_links = True      # Ignore hyperlinks
    h.ignore_emphasis = True   # Ignore bold/italic emphasis
    h.images_to_alt = True     # Convert images to alt text
    h.body_width = 0
    return h.handle(html)


def detect_block(status: Optional[int], title: str, text: str) -> Optional[str]:
    """Why a loaded page is a refusal (bot check, access denied) rather than content, or ``None``.

    ``status`` is the HTTP status of the displayed document, ``title`` its
    title, and ``text`` its text.  Only a page with less text than
    :data:`SHORT_PAGE_CHARS` can be a refusal: a longer page is content even
    with a refusal status, since some sites send their pages with one, and
    even if it uses a refusal's wording, since articles may quote it.  A
    shorter page is a refusal if its status is in :data:`BLOCK_STATUSES`, or
    its title or text reads like a bot check or an access-denied notice.
    HTTP 429 (Too Many Requests) is not a refusal status, since a rate limit
    is temporary: :class:`BatchBrowserManager` reports a short page with it as
    an error page, an ordinary failure.
    """
    if len(text) >= SHORT_PAGE_CHARS:
        return None
    if status in BLOCK_STATUSES:
        return f"HTTP {status}"
    if _BLOCK_TITLE.search(title or ""):
        return f"bot check or access denied (page title {title.strip()[:80]!r})"
    match = _BLOCK_TEXT.search(" ".join(text.split()))
    if match:
        return f"bot check or access denied ({match.group(0)!r})"
    return None


class BrowserNotInstalled(Exception):
    """The browser that captures pages is not installed."""

    def __init__(self):
        super().__init__(f"The browser that captures webpages is not installed. To install it, run: {INSTALL_BROWSER}")


@dataclass
class Capture:
    """The outcome of capturing one URL.

    On success, ``error`` is ``None``, and either ``pdf`` is the file that the
    URL serves, or ``text`` is the page's text as Markdown and ``screenshot`` a
    picture of it: PNG images of its parts from top to bottom.  ``final_url`` is
    the URL that served it, which differs from the URL requested after a
    redirect.

    On failure, ``error`` says why; ``blocked`` is true when the site refused
    the automated browser (see :func:`detect_block` and :data:`REFUSAL_ERRORS`),
    so that a person may still be able to capture the page.  ``status`` is the HTTP status of the document,
    when one was received.
    """

    screenshot: Optional[List[bytes]] = None
    text: Optional[str] = None
    pdf: Optional[bytes] = None
    error: Optional[str] = None
    blocked: bool = False
    status: Optional[int] = None
    final_url: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.error is None


class _SharedBrowser:
    """A browser for several pages at once, launched for the first one, and anew after it disconnected.

    It is the full browser also when ``headless``, that is, without a window:
    sites refuse the reduced "headless shell", which patchright starts by
    default, and browsers whose user agent tells that they have no window.

    Unless ``isolate_sites``, the sites in a page share processes.  Otherwise each
    has one of its own, also every advertisement: 130 processes and 16 GB for five
    news pages.  With ``set_per_page``, the language and the user agent are set
    for each page rather than for the whole browser.
    """

    def __init__(self, headless: bool, max_pages: int, isolate_sites: bool = False, set_per_page: bool = False):
        self.headless = headless
        self.isolate_sites = isolate_sites
        self.set_per_page = set_per_page
        self._slots = asyncio.Semaphore(min(max_pages, MAX_ISOLATED_PAGES) if isolate_sites else max_pages)
        self._capturing = 0
        self._unused = asyncio.Event()  # set while no capture has a slot
        self._unused.set()
        self.context_options: Dict[str, Any] = {"viewport": WINDOW, "ignore_https_errors": True}
        self._playwright: Optional[Playwright] = None
        self._browser: Optional[Browser] = None
        self._lock = asyncio.Lock()

    async def running(self) -> Browser:
        """The browser, launched if necessary; raises :class:`BrowserNotInstalled` if there is none."""
        async with self._lock:
            if self._browser is not None and not self._browser.is_connected():
                await self._close()
            if self._browser is None:
                try:
                    self._browser = await self._launch()
                except BaseException as exc:
                    await self._close()
                    if isinstance(exc, PlaywrightError) and "Executable doesn't exist" in exc.message:
                        raise BrowserNotInstalled from exc
                    raise
            return self._browser

    async def _launch(self) -> Browser:
        self._playwright = await async_playwright().start()

        async def launch(*args: str) -> Browser:
            return await self._playwright.chromium.launch(
                headless=self.headless,
                channel="chromium",  # the full browser also without a window
                chromium_sandbox=sys.platform != "linux",  # containers and some distributions do not support it
                args=args,
            )

        # Cloudflare's bot check fails unless it has a process of its own
        args = [] if self.isolate_sites else ["--disable-site-isolation-trials",
                                              "--isolate-origins=https://challenges.cloudflare.com"]
        browser = await launch(*args)
        version = await (await browser.new_browser_cdp_session()).send("Browser.getVersion")
        user_agent = version["userAgent"].replace("HeadlessChrome", "Chrome")
        if self.set_per_page:
            self.context_options |= {"locale": "en-US", "user_agent": user_agent}
            return browser
        await browser.close()
        return await launch("--accept-lang=en-US,en", f"--user-agent={user_agent}", *args)

    @asynccontextmanager
    async def slot(self) -> AsyncIterator[None]:
        """The turn of one capture: the browser shows only so many pages at once."""
        async with self._slots:
            self._capturing += 1
            self._unused.clear()
            try:
                yield
            finally:
                self._capturing -= 1
                if not self._capturing:
                    self._unused.set()

    async def stop(self) -> None:
        """Close the browser, once the captures in it have ended."""
        # A capture that is cancelled closes its pages before it ends, and what waited for it may be here earlier:
        # asyncio.gather() goes on as soon as the first of its tasks is cancelled.  A browser that is asked to
        # close while its pages are being closed sometimes does not close at all.
        try:
            await asyncio.wait_for(self._unused.wait(), 10)  # as long as a capture gets to close its pages
        except TimeoutError:
            pass
        async with self._lock:
            await self._close()

    async def _close(self) -> None:
        """Close the browser and the driver; each step is bounded so that a hung browser cannot block shutdown."""
        browser, playwright = self._browser, self._playwright
        self._browser = self._playwright = None
        for close in ((browser.close if browser else None), (playwright.stop if playwright else None)):
            if close is not None:
                try:
                    await asyncio.wait_for(close(), 15)
                except Exception:
                    pass


class BatchBrowserManager:
    """Captures pages concurrently in one shared browser, and in others those that a site refuses it.

    At most ``max_concurrent_pages`` captures run at once; the others wait for
    a slot.  Each attempt gets a fresh browser context and is bounded by
    ``page_timeout`` seconds, counted from when it gets its slot, so waiting
    in the queue never uses up a URL's time.  An attempt that times out,
    raises, or gets only a part of a file is retried up to ``max_retries``
    attempts in total, and the browser is restarted if it disconnected; an
    attempt during which the browser disconnected is repeated once without
    counting, since another page may have crashed the shared browser.  These
    outcomes are reported without retrying:

    * the page did not load (DNS or connection errors, a file other than a PDF,
      no HTML received within ``navigation_timeout``);
    * the server answered with HTTP 429 (Too Many Requests) or a 5xx status
      and a page with less text than :data:`SHORT_PAGE_CHARS`, an error page;
    * the page stayed blank.

    Sites differ in the browsers that they refuse.  A page that was refused (see
    :func:`detect_block` and :data:`REFUSAL_ERRORS`) is therefore tried in the
    next kind of browser (see :class:`_SharedBrowser`), which is started when it
    is first needed.

    A page that is still loading after a while is captured as far as it has
    loaded.  Pages with other statuses, such as 404, are captured as they
    render.
    """

    def __init__(self, headless: bool = True, max_retries: int = 3, max_concurrent_pages: int = 10,
                 page_timeout: float = 90.0, navigation_timeout: float = 30.0):
        self.max_retries = max(1, max_retries)
        self.page_timeout = page_timeout
        self.navigation_timeout = navigation_timeout
        self._browsers = [_SharedBrowser(headless, max_concurrent_pages),
                          _SharedBrowser(headless, max_concurrent_pages, isolate_sites=True),
                          _SharedBrowser(headless, max_concurrent_pages, set_per_page=True)]

    async def __aenter__(self):
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.stop()

    async def start(self):
        """Launch the browser if it is not running; raises :class:`BrowserNotInstalled` if there is none."""
        await self._browsers[0].running()

    async def stop(self):
        """Close the browsers."""
        await asyncio.gather(*(browser.stop() for browser in self._browsers))

    async def capture(self, url: str, logger: Logger) -> Capture:
        """Open ``url`` and capture what it shows; see :class:`Capture`."""
        for browser in self._browsers:
            capture = await self._capture_with(browser, url, logger)
            if not capture.blocked:
                break
            logger.info(f"The site refused the browser ({capture.error}): {url}")
        return capture

    async def _capture_with(self, browser: _SharedBrowser, url: str, logger: Logger) -> Capture:
        async with browser.slot():
            logger.info(f"Capturing {url}")
            failure = Capture(error="not attempted")
            attempt, repeated = 1, False
            while attempt <= self.max_retries:
                running = await browser.running()
                context: Optional[BrowserContext] = None
                try:
                    async with asyncio.timeout(self.page_timeout):
                        context = await running.new_context(**browser.context_options)
                        capture = await self._capture_in(context, url, logger)
                    if capture.error != FILE_INCOMPLETE:
                        return capture
                    failure = capture
                except TimeoutError:
                    failure = Capture(error=f"timed out after {self.page_timeout:.0f}s")
                except Exception as e:
                    failure = Capture(error=f"{type(e).__name__}: {e}".splitlines()[0])
                finally:
                    if context is not None:  # outside the timeout, so that closing cannot discard a finished capture
                        try:
                            await asyncio.wait_for(context.close(), 10)
                        except Exception:
                            pass
                if not running.is_connected() and not repeated:  # it failed, possibly because of another page
                    repeated = True
                    logger.warning(f"Attempt {attempt}/{self.max_retries} for {url} is repeated "
                                   f"because the browser disconnected: {failure.error}")
                    continue
                logger.warning(f"Attempt {attempt}/{self.max_retries} failed for {url}: {failure.error}")
                attempt += 1
            return failure

    async def _capture_in(self, context: BrowserContext, url: str, logger: Logger) -> Capture:
        """Open ``url`` in a new page of ``context`` and capture it; the caller closes ``context``."""
        page = await context.new_page()
        tab = Tab(page, await context.new_cdp_session(page))
        await tab.watch_documents()

        async def capture_page() -> Capture:
            return await tab.load(url, logger, self.navigation_timeout) or await tab.read()
        return await tab.page_or_file(capture_page())


class Document(NamedTuple):
    """A document that a tab received."""

    id: str
    path: Tuple[str, ...] = ()
    """The URLs that led to it: the one that was requested, and each one that the site redirected to."""
    status: Optional[int] = None
    """The HTTP status that it came with."""


class Tab:
    """A page in a browser, opened to capture what one URL shows.

    A file, which the browser would show in its PDF viewer or download, is read
    here instead, if ``wants_file`` says so for the URLs that led to it; by
    default, every one is.  The page is closed once a PDF has been read; after any
    other file, it stays as it is, as after a download that it started.

    ``used`` tells whether somebody has done something with the page since
    :meth:`load` opened it: clicked or typed in it, which :meth:`watch_input`
    notices, or led it on from the address bar.  Otherwise, what it shows is what
    the site itself has led to.  ``noticed`` is called with what they do:
    ``"input"`` when they click or type, ``"frame"`` when they do so in a frame
    of the page, which is known only of the first time, and ``"move"`` when they
    move the pointer.
    """

    def __init__(self, page: Page, cdp: CDPSession):
        self.page = page
        self.close: Callable[[], Awaitable[None]] = page.close
        self.wants_file: Callable[[Tuple[str, ...]], bool] = lambda path: True
        self.file: Optional[asyncio.Task[Capture]] = None
        """Reads the file that the site has sent, if there is one."""
        self.used = False
        self.touched: Set[str] = set()
        """The IDs of the documents in which somebody has clicked or typed."""
        self.noticed: Callable[[str], None] = lambda kind: None
        # Since when there is a document that cannot tell yet of what they do.  Once the next one is on its way, the browser
        # does not connect it any more
        self._deaf_since: Optional[float] = None
        self._cdp = cdp
        self._received: Dict[str, Document] = {}
        self._pdfs: Dict[str, bytes] = {}  # those that the browser's viewer got, by the document's ID
        self._status: Optional[int] = None  # of the last document received
        self._fetching: Set[str] = set()  # the requests under way by which the page gets what it shows
        self._fetched = time.monotonic()  # when the last of them ended
        self._opening = False  # whether the next document is the one that load() asks for
        self._announced = ""  # why the page itself asks for the next document, if it does
        self.has_crashed = False

        async def crashed(_: Page) -> None:
            self.has_crashed = True
            await self.close()  # which ends what waits for an answer, since a crashed tab gives none
        page.on("crash", crashed)

    async def target(self) -> str:
        """The browser's ID of the page."""
        return (await self._cdp.send("Target.getTargetInfo"))["targetInfo"]["targetId"]

    async def document(self) -> Document:
        """The document that the page shows, so the last one after redirects and passed bot checks."""
        document_id = (await self._cdp.send("Page.getFrameTree"))["frameTree"]["frame"]["loaderId"]
        return self._received.get(document_id, Document(document_id))

    async def page_or_file(self, page: Coroutine[Any, Any, Capture]) -> Capture:
        """What ``page``, the steps to capture the page, returns, or the file if the site sends one meanwhile."""
        capture = None
        try:
            capture = await page
        except PlaywrightError as exc:
            if self.has_crashed:
                raise PlaywrightError(TAB_CRASHED) from exc
            if self.file is None:
                raise
        if self.file is None:
            return capture
        file = await self.file
        return file if file.ok or capture is None or not capture.ok else capture

    async def load(self, url: str, logger: Logger, navigation_timeout: float) -> Optional[Capture]:
        """Open ``url`` and wait until it has loaded; returns the failure if nothing came from the site."""
        page, error = self.page, None
        self._opening, self.used = True, False
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=navigation_timeout * 1000)
        except PlaywrightTimeoutError:
            error = f"no response within {navigation_timeout:.0f}s"
        except PlaywrightError as e:
            error = re.sub(r"^Page\.goto: | at \S+$", "", str(e).splitlines()[0])
        if page.url in ("", "about:blank") or page.url.startswith("chrome-error://"):
            if self._status is not None and self._status >= 400:  # without a page, so that the browser shows its own
                return _error_page(self._status)
            if "Download is starting" in (error or ""):  # as ``wants_file`` has decided
                return Capture(error="the site sends it as a file to download")
            return _not_loaded(error or await self._network_error())
        if error is not None:
            logger.info(f"Navigation error ({error}); capturing what has loaded: {url}")
        await self.settle()
        return None

    async def _network_error(self) -> Optional[str]:
        """The error of the network that the browser's own error page names, if the tab shows this page."""
        try:
            code = re.search(r"\bERR_[A-Z0-9_]+\b", await self.page.evaluate("() => document.body?.innerText || ''"))
        except PlaywrightError:
            return None
        return f"net::{code.group()}" if code else None

    async def settle(self) -> None:
        """Wait until the page has loaded, passed a bot check that needs no person, and shows text and what it fetches.

        A web app shows its frame at once, which has text, and what it is about
        only when its own requests have been answered.
        """
        page = self.page
        await _wait_for_load(page, LOAD_SECONDS)
        passed = f"() => !/{_JS_CHALLENGE_TITLE.pattern}/i.test(document.title)"
        if not await _wait_until(page, passed, 0):
            await _wait_until(page, passed, CHALLENGE_SECONDS)
            await _wait_for_load(page, CHALLENGE_SECONDS)
        await _wait_until(page, _HAS_TEXT, TEXT_SECONDS)
        end = time.monotonic() + FETCH_SECONDS
        while (self._fetching or time.monotonic() - self._fetched < QUIET_SECONDS) and time.monotonic() < end:
            await asyncio.sleep(0.1)

    async def read(self, judge: bool = True) -> Capture:
        """Capture what the page shows now; without ``judge``, also what reads like a refusal or an error page."""
        page = self.page
        if "unreachableUrl" in (await self._cdp.send("Page.getFrameTree"))["frameTree"]["frame"]:
            return _not_loaded(await self._network_error())  # the page has led on to an address from which nothing came
        final_url = page.url  # before scrolling, which some pages answer by changing their URL
        await self._resize(WINDOW["height"])  # somebody may have made the window wider, so that the page is less high
        await self._resize(min(await _scroll_through(page), MAX_HEIGHT))
        await asyncio.sleep(0.5)  # for what reacts to scrolling, such as a header that hides
        await _wait_until(page, _IMAGES_LOADED, IMAGE_SECONDS, MAX_HEIGHT)
        screenshot = await _take_screenshot(self._cdp)
        text = await asyncio.to_thread(html_to_markdown, await page.evaluate(_PAGE_HTML))  # slow on large pages

        status = (await self.document()).status
        if not judge:
            return Capture(screenshot=screenshot, text=text, status=status, final_url=final_url)
        block = detect_block(status, await page.title(), text)
        if block is not None:
            return Capture(error=f"blocked: {block}", blocked=True, status=status)
        if status is not None and (status == 429 or status >= 500) and len(text) < SHORT_PAGE_CHARS:
            return _error_page(status)
        if not text.strip() and await asyncio.to_thread(_is_blank, screenshot[0]):
            return Capture(error="the page is blank", status=status)
        return Capture(screenshot=screenshot, text=text, status=status, final_url=final_url)

    async def read_pdf(self) -> Capture:
        """The PDF that the browser's viewer shows; the site has to send it again if the page came with it."""
        document, url = await self.document(), self.page.url
        if document.id in self._pdfs:
            return Capture(pdf=self._pdfs[document.id], status=document.status, final_url=url)
        resource = (await self._cdp.send("Network.loadNetworkResource", {
            "frameId": await self._frame(), "url": url, "options": {"disableCache": False, "includeCredentials": True},
        }))["resource"]
        if not resource["success"]:
            return Capture(error=f"the file could not be read: {resource.get('netErrorName', 'no answer')}")
        headers = {name.lower(): value for name, value in resource.get("headers", {}).items()}
        return await self._read_stream(resource["stream"], url, headers)

    async def _resize(self, height: int) -> None:
        # page.set_viewport_size() resizes the browser's window too, by the wrong height if it has a toolbar
        await self._cdp.send("Emulation.setDeviceMetricsOverride",
                             {**WINDOW, "height": height, "deviceScaleFactor": 1, "mobile": False})

    @asynccontextmanager
    async def undisturbed(self) -> AsyncIterator[None]:
        """Ignore what somebody clicks, types, or scrolls in the page, and give it back the size of its window."""
        await self._cdp.send("Input.setIgnoreInputEvents", {"ignore": True})
        try:
            yield
        finally:
            for command, values in (("Emulation.clearDeviceMetricsOverride", {}),
                                    ("Input.setIgnoreInputEvents", {"ignore": False})):
                try:
                    await self._cdp.send(command, values)
                except PlaywrightError:  # the page is closed
                    pass

    async def _frame(self) -> str:
        return (await self._cdp.send("Page.getFrameTree"))["frameTree"]["frame"]["id"]

    async def watch_documents(self) -> None:
        """Look at each document that the page receives before the browser does; to be called before the first one."""
        frame = await self._frame()

        def announced(event: dict) -> None:
            if event["frameId"] == frame:
                self._announced = event["reason"]
                if self._deaf_since is not None and time.monotonic() - self._deaf_since > 0.1:
                    self.used = True  # perhaps, since there was time for a click

        async def paused(event: dict) -> None:
            status = event.get("responseStatusCode")
            if event["frameId"] == frame and status is not None:
                url = event["request"]["url"]
                document_id = event.get("networkId", "")  # the same for all requests of a chain of redirects
                if document_id not in self._received:
                    self.used = not self._opening and (self.used or self._announced in ("", "anchorClick"))
                    self._opening, self._announced = False, ""
                led_here = self._received.get(document_id, Document(document_id)).path
                document = self._received[document_id] = Document(document_id, (*led_here, url), status)
                headers = {header["name"].lower(): header["value"].lower()
                           for header in event.get("responseHeaders", ())}
                kind = headers.get("content-type", "")
                is_file = ("pdf" in kind or "octet-stream" in kind
                           or headers.get("content-disposition", "").startswith("attachment"))
                if is_file and not 300 <= status < 400:
                    if self.wants_file(document.path):
                        self.file = asyncio.ensure_future(self._capture_file(event["requestId"], url, status, headers))
                        return
                    if "pdf" in kind:
                        await self._keep_pdf(event["requestId"], document_id, headers)
                self._status = status
            try:
                await self._cdp.send("Fetch.continueRequest", {"requestId": event["requestId"]})
            except PlaywrightError:  # the page has gone on to another document, or is closed
                pass

        def fetching(event: dict) -> None:
            # A script from a blob: or data: URL, as workers are started with, is never reported as finished
            if (event.get("frameId") == frame and event.get("type") in FETCHES
                    and event["request"]["url"].startswith("http")):
                self._fetching.add(event["requestId"])

        def fetched(event: dict) -> None:
            self._fetching.discard(event["requestId"])
            self._fetched = time.monotonic()

        self._cdp.on("Network.requestWillBeSent", fetching)
        self._cdp.on("Network.loadingFinished", fetched)
        self._cdp.on("Network.loadingFailed", fetched)
        await self._cdp.send("Network.enable", {"maxTotalBufferSize": 0, "maxResourceBufferSize": 0})  # keeps no bodies
        self._cdp.on("Page.frameRequestedNavigation", announced)
        await self._cdp.send("Page.enable")
        self._cdp.on("Fetch.requestPaused", paused)
        await self._cdp.send("Fetch.enable", {"patterns": [{"resourceType": "Document", "requestStage": "Response"}]})

    async def watch_input(self) -> None:
        """Notice what somebody does in the page.

        The browser tells of it at once, and so before the next document arrives
        to which that leads.  The page's own scripts cannot notice this.
        """
        world = "mind2web2"
        documents: Dict[str, str] = {}  # by the names of the functions that tell

        async def listen(frame: dict, script: str = "") -> None:
            if "parentId" in frame:
                return
            self._deaf_since = arrived = time.monotonic()
            name = f"tell{len(documents)}"
            documents[name] = frame["loaderId"]
            try:
                made = await self._cdp.send("Page.createIsolatedWorld", {"frameId": frame["id"], "worldName": world})
                context = made["executionContextId"]
                await self._cdp.send("Runtime.addBinding", {"name": name, "executionContextId": context})
                await self._cdp.send("Runtime.evaluate", {"contextId": context, "expression":
                    f"{script}; tell = {name}; for (const kind of untold.splice(0)) tell(kind)"})
            except PlaywrightError:  # the page has gone on to another document, or is closed
                return
            if self._deaf_since == arrived:
                self._deaf_since = None

        async def arrived(event: dict) -> None:
            await listen(event["frame"])

        async def reopened(event: dict) -> None:
            await listen(event["frame"], _TELL_OF_INPUT)  # since document.open() has removed the listeners

        def told(event: dict) -> None:
            kind, is_first = event["payload"], not self.used
            if kind != "move":
                self.used = True
                self.touched.add(documents[event["name"]])
            if kind != "frame" or is_first:  # scripts can move the focus as well, again and again
                self.noticed(kind)

        self._cdp.on("Runtime.bindingCalled", told)
        self._cdp.on("Page.frameNavigated", arrived)
        self._cdp.on("Page.documentOpened", reopened)
        await self._cdp.send("Page.enable")
        await self._cdp.send("Page.addScriptToEvaluateOnNewDocument", {"source": _TELL_OF_INPUT, "worldName": world})
        await listen((await self._cdp.send("Page.getFrameTree"))["frameTree"]["frame"], _TELL_OF_INPUT)

    async def _capture_file(self, request_id: str, url: str, status: int, headers: Dict[str, str]) -> Capture:
        capture = await self._read_file(request_id, url, headers)
        capture.status = status
        try:
            if capture.ok:
                await self.close()  # which ends the navigation, as that would wait for the document
            else:
                await self._cdp.send("Fetch.failRequest", {"requestId": request_id, "errorReason": "Aborted"})
        except PlaywrightError:
            pass
        return capture

    async def _keep_pdf(self, request_id: str, document_id: str, headers: Dict[str, str]) -> None:
        """Keep a PDF that the browser's viewer is about to get, since the site may send it only once."""
        try:
            response = await self._cdp.send("Fetch.getResponseBody", {"requestId": request_id})
        except PlaywrightError:
            return
        data = base64.b64decode(response["body"]) if response["base64Encoded"] else response["body"].encode()
        if is_pdf(data) and len(data) <= MAX_PDF_BYTES and _is_complete(data, headers):
            self._pdfs = {document_id: data}

    async def _read_file(self, request_id: str, url: str, headers: Dict[str, str]) -> Capture:
        try:
            body = await self._cdp.send("Fetch.takeResponseBodyAsStream", {"requestId": request_id})
        except PlaywrightError:  # the page is closed, or has gone on to another document
            return Capture(error=FILE_INCOMPLETE)
        return await self._read_stream(body["stream"], url, headers)

    async def _read_stream(self, stream: str, url: str, headers: Dict[str, str]) -> Capture:
        data = bytearray()
        try:
            while True:
                read = self._cdp.send("IO.read", {"handle": stream, "size": PART_BYTES})
                part = await asyncio.wait_for(read, PART_SECONDS)
                data += base64.b64decode(part["data"]) if part.get("base64Encoded") else part["data"].encode()
                if (part["eof"] or len(data) >= 1024) and not is_pdf(data):
                    return Capture(error="the URL serves a file that is not a PDF")
                if len(data) > MAX_PDF_BYTES:
                    return Capture(error=f"the PDF is larger than {MAX_PDF_BYTES >> 20} MB")
                if part["eof"] and _is_complete(data, headers):
                    return Capture(pdf=bytes(data), final_url=url)
                if part["eof"]:
                    return Capture(error=FILE_INCOMPLETE)
        except (PlaywrightError, TimeoutError):
            return Capture(error=FILE_INCOMPLETE)


def _is_complete(pdf: Union[bytes, bytearray], headers: Dict[str, str]) -> bool:
    """Whether all of a PDF has arrived: the browser does not tell if the connection broke off."""
    length = headers.get("content-length", "")
    if length.isdigit() and "content-encoding" not in headers:
        return len(pdf) >= int(length)
    return b"%%EOF" in pdf[-2048:]


async def _wait_for_load(page: Page, seconds: float) -> None:
    """Wait until the page has loaded, for at most ``seconds``."""
    try:
        await page.wait_for_load_state("load", timeout=seconds * 1000)
    except PlaywrightError:
        pass


async def _wait_until(page: Page, condition: str, seconds: float, argument: Any = None) -> bool:
    """Wait until ``condition``, a JavaScript function, returns true in the page, for at most ``seconds``.

    Returns whether it did.
    """
    end = time.monotonic() + seconds
    while True:
        try:
            if await page.evaluate(condition, argument):
                return True
        except PlaywrightError:  # the page is loading anew, for example after a passed bot check
            pass
        if time.monotonic() >= end:
            return False
        await asyncio.sleep(0.1)


async def _scroll_through(page: Page) -> int:
    """Scroll through the page and back to its top, so that what it loads when it comes into view is loaded.

    Returns the height of a window that shows all of the page.
    """
    top = 0
    while True:
        position = await page.evaluate(_SCROLL_TO, top)
        await asyncio.sleep(0.1)
        top += position["inView"]
        if top >= min(position["total"], MAX_HEIGHT):
            break
    await page.evaluate(_SCROLL_TO, 0)
    return position["window"]


def _not_loaded(error: Optional[str]) -> Capture:
    """The outcome for a URL of which the browser shows nothing but its own error page, with the network's error."""
    error = error or "the browser showed an error page"
    if any(code in error for code in REFUSAL_ERRORS):
        return Capture(error=f"blocked: it broke off the connection ({error})", blocked=True)
    return Capture(error=f"navigation failed: {error}")


def _error_page(status: int) -> Capture:
    """The outcome for a URL that gives an HTTP error and no content."""
    blocked = status in BLOCK_STATUSES
    return Capture(error=f"blocked: HTTP {status}" if blocked else f"HTTP {status}", blocked=blocked, status=status)


def _is_blank(image: bytes) -> bool:
    """Whether an image shows nothing but one color."""
    with Image.open(io.BytesIO(image)) as picture:
        return all(low == high for low, high in picture.convert("RGB").getextrema())


async def _take_screenshot(cdp: CDPSession) -> List[bytes]:
    """The page from its top to :data:`MAX_HEIGHT`, as PNG images of at most :data:`PIECE_HEIGHT`.

    The window keeps its size: a taller one would stretch what is as high as the window.
    """
    content = (await cdp.send("Page.getLayoutMetrics"))["cssContentSize"]
    height = max(1, min(int(content["height"]), MAX_HEIGHT))
    pieces = []
    for top in range(0, height, PIECE_HEIGHT):
        clip = {"x": 0, "y": top, "width": WINDOW["width"], "height": min(PIECE_HEIGHT, height - top), "scale": 1}
        piece = await cdp.send("Page.captureScreenshot", {"format": "png", "optimizeForSpeed": True,
                                                          "captureBeyondViewport": True, "clip": clip})
        pieces.append(base64.b64decode(piece["data"]))
    return pieces
