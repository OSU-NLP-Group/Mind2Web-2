"""The app's server: it tells what the pages are, sends the files that show them, and does what the person asks for.

An open page of the app listens to ``/api/events``.  It first gets every task,
and then each one that has changed, also if another program changed it, such as
the crawler or a command of ``mind2web2 pages``.  So the requests that change
something have no answer of their own.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import mimetypes
import os
import shlex
import socket
import tempfile
import threading
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from typing import Any, AsyncIterator, Callable, Dict, Hashable, Iterable, List, Optional, Sequence, Tuple, TypeVar

import uvicorn
from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel

from ..capture_files import hint, read_files
from ..capture_window import CaptureWindow, Job, WindowError
from ..citations import Line
from ..config import EvaluatorConfig
from ..review import AgentPages, CapturedPage, Decision, PageNotFound, agent_names
from ..thumbnails import top_of_page
from ..utils.cache_filesys import CacheFileSys, Entry
from ..utils.page_info_retrieval import Capture
from ..utils.pdf import MAX_IMAGE_PAGES, pdf_page_image, pdf_pages, pdf_sizes
from ..utils.url_tools import page_key
from .guard import ANY_ADDRESS, LOOPBACK_HOSTS, LocalRequestGuard

STATIC_DIR = Path(__file__).parent / "static"
THUMBNAIL = (480, 600)
"""The size of a thumbnail, which shows the top of the page."""
LOOK_EVERY = 1.0
"""How often to look for what other programs have changed, in seconds."""

# The types of the app's own files.  Programs can register others on Windows, with which a browser refuses the files
for suffix, media_type in {".html": "text/html", ".js": "text/javascript", ".css": "text/css",
                           ".svg": "image/svg+xml", ".woff2": "font/woff2"}.items():
    mimetypes.add_type(media_type, suffix)

T = TypeVar("T")
logger = logging.getLogger(__name__)


class Desk:
    """What every open page of the app shares: the agents' pages, and the browser window that captures some of them."""

    def __init__(self, cache_dir: Path, answers_dir: Path, command: str, **window_options):
        self.cache_dir = cache_dir
        self.answers_dir = answers_dir
        self.command = command
        self.config = EvaluatorConfig()
        self.closing = False
        self.window = CaptureWindow(self._store, logger, lambda job: self.tell(), **window_options)
        self._pages: Dict[str, AgentPages] = {}
        self._asking: Dict[str, asyncio.Lock] = {}
        self._tasks: Dict[Tuple[str, str], Tuple[Hashable, Dict[str, Any]]] = {}  # as told last, with the states then
        self._news = asyncio.Event()

    def agents(self) -> List[str]:
        return agent_names(self.cache_dir, self.answers_dir)

    async def ask(self, agent: str, question: Callable[[AgentPages], T]) -> T:
        """What ``question`` finds out about an agent's pages, or changes; they get one question at a time."""
        if agent not in self._pages:
            if agent not in self.agents():
                raise HTTPException(404, f"There is no agent {agent!r}")
            self._pages[agent] = AgentPages(agent, self.cache_dir, self.answers_dir)
            self._asking[agent] = asyncio.Lock()
        async with self._asking[agent]:
            return await asyncio.to_thread(question, self._pages[agent])

    # ------------------------------------------------------------------ what the open pages are told

    def tell(self) -> None:
        """Let the open pages of the app know at once that something has changed."""
        self._news.set()
        self._news = asyncio.Event()

    async def events(self, agent: str) -> AsyncIterator[str]:
        """Everything about an agent's pages, and from then on what changes."""
        config = self.config
        yield _event("agent", {"agent": agent, "agents": self.agents(), "command": self.command, "judge": {
            "width": config.image_max_width, "height": config.image_max_height, "pdf_pages": MAX_IMAGE_PAGES}})
        # Tasks and jobs are told also if there are none, since the page waits for them, or may know of some from before
        known: Optional[Dict[str, Hashable]] = None
        jobs: Optional[List[Dict[str, Any]]] = None
        while not self.closing:
            news = self._news
            states = await self.ask(agent, _states)
            if states != known:
                changed = [await self._task(agent, task_id, state) for task_id, state in states.items()
                           if known is None or known.get(task_id) != state]
                known = states
                yield _event("tasks", {"order": list(states), "changed": changed})
            told, jobs = jobs, [{"id": page.id, "state": job.state, "message": job.message}
                                for job, page in self._jobs(agent)]
            if jobs != told:
                yield _event("jobs", jobs)
            try:
                await asyncio.wait_for(news.wait(), LOOK_EVERY)
            except TimeoutError:
                pass

    async def _task(self, agent: str, task_id: str, state: Hashable) -> Dict[str, Any]:
        """What the open pages are told about a task in this state.

        Each task is a question of its own, so that a decision need not wait for
        all of them.  A page that is looked at again needs all, so they are kept.
        """
        if self._tasks.get((agent, task_id), (None,))[0] != state:
            self._tasks[agent, task_id] = (state, await self.ask(agent, lambda pages: _task(pages, task_id)))
        return self._tasks[agent, task_id][1]

    # ------------------------------------------------------------------ captures

    async def capture(self, agent: str, ids: List[str]) -> None:
        """Capture pages in the browser window, unless that is under way."""
        pages = await self.ask(agent, lambda pages: pages.by_ids(ids))
        under_way = {page.id for job, page in self._jobs(agent) if not job.over}
        try:
            await self.window.add([Job(page.url, by_hand=page.looks_right, owner=(agent, page))
                                   for page in pages if page.id not in under_way])
        finally:
            self.tell()

    def under_way(self, agent: str, ids: Iterable[str]) -> List[Job]:
        """The captures of these pages that are under way."""
        ids = set(ids)
        return [job for job, page in self._jobs(agent) if not job.over and page.id in ids]

    def _jobs(self, agent: str) -> List[Tuple[Job, CapturedPage]]:
        return [(job, job.owner[1]) for job in self.window.jobs if job.owner[0] == agent]

    async def _store(self, job: Job, capture: Capture) -> None:
        agent, page = job.owner
        await self.ask(agent, lambda pages: pages.store(page, capture, confirmed=job.confirmed))

    async def close(self) -> None:
        self.closing = True
        self.tell()
        await self.window.close()


def _known(pages: AgentPages, task_id: str) -> str:
    """The task that a request names, if there is such a task."""
    if task_id not in pages.task_ids():
        raise HTTPException(404, f"There is no task {task_id!r}")
    return task_id


def _event(name: str, data: Any) -> str:
    return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _states(pages: AgentPages) -> Dict[str, Hashable]:
    """The state of each task, which changes with its pages."""
    return {task_id: pages.state(task_id) for task_id in pages.task_ids()}


def _task(pages: AgentPages, task_id: str) -> Dict[str, Any]:
    try:
        listed = pages.pages(task_id)
    except (ValueError, OSError) as exc:  # its cache cannot be read
        return {"id": task_id, "runs": [], "answers": "", "pages": [], "problem": str(exc)}
    return {"id": task_id, "runs": pages.runs(task_id), "problem": "",
            "answers": str(hash(pages.state(task_id)[1:])),  # differs once an answer has changed
            "pages": [{"id": page.id, "url": page.url, "status": page.status, "attention": page.needs_attention,
                       "message": page.finding.message if page.finding else "", "runs": page.cited_by,
                       "type": page.entry.type, "file": page.entry.file, "final_url": page.entry.final_url,
                       "time": page.entry.time, "attempts": page.entry.attempts,
                       "cited_for": "" if page.entry.stored else _cited_for(pages, page)} for page in listed]}


def _cited_for(pages: AgentPages, page: CapturedPage) -> str:
    """What an answer cites the page for, in a few words, for the sheet to show in place of the page."""
    for found in pages.passages(page).values():
        for passage in found:
            text = passage.line.text if len(passage.line.text) > 40 else " ".join([*passage.above[-1:], passage.line.text])
            return text if len(text) <= 200 else text[:200].rsplit(" ", 1)[0] + "…"
    return ""


def _answers(pages: AgentPages, task_id: str) -> Dict[str, Any]:
    """The answers to a task line by line, and where they cite each page."""
    listed = pages.pages(task_id)
    ids = {page_key(page.url): page.id for page in listed}

    def as_json(line: Line) -> Dict[str, Any]:
        return {"number": line.number, "kind": line.kind, "level": line.level, "reference": line.reference,
                "pieces": [[piece.text, piece.bold, sorted({ids[pages.listed_as(task_id, key)] for key in piece.pages})]
                           for piece in line.pieces]}

    return {"answers": {run: [as_json(line) for line in pages.answer(task_id, run)] for run in pages.runs(task_id)},
            "passages": {page.id: [{"run": run, "line": passage.line.number, "above": passage.above}
                                   for run, found in pages.passages(page).items() for passage in found]
                         for page in listed}}


# ------------------------------------------------------------------ the files of a page


def _kept(entry: Entry) -> Dict[str, str]:
    """How long the open pages of the app may keep a file: forever, since its name stands for its content.

    Only the entries of earlier versions, which have no time, are named by their URL.
    """
    return {"Cache-Control": "private, max-age=31536000, immutable" if entry.time else "no-cache"}


def _jpeg(image: Image.Image, quality: int) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=quality, optimize=True)
    return buffer.getvalue()


def _text(cache: CacheFileSys, entry: Entry, max_bytes: int) -> Dict[str, Any]:
    """The text of the page, and how many of its characters the judge reads."""
    text = ("\n".join(text for text, _ in pdf_pages(cache.pdf(entry), 1, max_images=0)) if entry.type == "pdf"
            else cache.text(entry))
    data = text.encode("utf-8", errors="replace")
    return {"text": data.decode("utf-8"), "read": len(data[:max_bytes].decode("utf-8", errors="ignore"))}


# ------------------------------------------------------------------ the app


class _AppFiles(StaticFiles):
    """The app's own files, for which the browser asks every time whether they have changed, as with a new version."""

    def file_response(self, *args, **kwargs) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


class PagesRequest(BaseModel):
    agent: str
    ids: List[str]


class NewPage(BaseModel):
    agent: str
    task: str
    url: str


def create_app(cache_dir: Path, answers_dir: Path, start: str = "", allowed_hosts: Iterable[str] = LOOPBACK_HOSTS,
               command: str = "uv run mind2web2 review", **window_options) -> FastAPI:
    """The app for the agents in these directories, which opens with the pages of the agent ``start``.

    ``command`` starts it, which it tells once it has been stopped.
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        await desk.close()

    app = FastAPI(title="Mind2Web 2: page review", lifespan=lifespan)
    desk = app.state.desk = Desk(Path(cache_dir), Path(answers_dir), command, **window_options)
    drawing = asyncio.Semaphore(4)  # images take much memory while they are scaled

    @app.exception_handler(PageNotFound)
    async def not_found(request: Request, exc: PageNotFound):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(ValueError)
    async def refused(request: Request, exc: ValueError):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(WindowError)
    async def no_window(request: Request, exc: WindowError):
        return JSONResponse({"detail": str(exc)}, status_code=503)

    # ---- what there is

    @app.get("/api/agents")
    async def agents():
        names = desk.agents()
        return {"agents": names, "start": start if start in names else names[0] if names else ""}

    @app.get("/api/events")
    async def events(agent: str):
        await desk.ask(agent, lambda pages: None)  # so that an unknown agent is an error, not an empty stream
        return StreamingResponse(desk.events(agent), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    @app.get("/api/answers")
    async def answers(agent: str, task: str):
        return await desk.ask(agent, lambda pages: _answers(pages, _known(pages, task)))

    # ---- the files of a page

    async def stored(agent: str, task: str, file: str, type: str = "") -> Tuple[CacheFileSys, Entry]:
        def find(pages: AgentPages) -> Tuple[CacheFileSys, Entry]:
            cache = pages.cache(_known(pages, task))
            for entry in cache.entries():
                if entry.stored and entry.file == file and type in ("", entry.type):
                    return cache, entry
            raise HTTPException(404, "Nothing is stored under this name")
        return await desk.ask(agent, find)

    async def read(what: Callable[[], T]) -> T:
        """What ``what`` reads of a stored page, in a thread.

        The page's files are gone if it has been stored anew meanwhile.  The
        app has such requests under way, for the picture that it showed until then.
        """
        try:
            return await asyncio.to_thread(what)
        except FileNotFoundError:
            raise HTTPException(404, "Nothing is stored under this name") from None

    @app.get("/files/{agent}/{task}/{file}/thumbnail")
    async def thumbnail(agent: str, task: str, file: str):
        cache, entry = await stored(agent, task, file)
        async with drawing:
            data = await read(lambda: _jpeg(top_of_page(cache, entry, *THUMBNAIL), quality=75))
        return Response(data, media_type="image/jpeg", headers=_kept(entry))

    @app.get("/files/{agent}/{task}/{file}/screenshot")
    async def screenshot(agent: str, task: str, file: str):
        cache, entry = await stored(agent, task, file, "web")
        return Response(await read(lambda: cache.screenshot(entry)), media_type="image/jpeg", headers=_kept(entry))

    @app.get("/files/{agent}/{task}/{file}/text")
    async def text(agent: str, task: str, file: str):
        cache, entry = await stored(agent, task, file)
        return JSONResponse(await read(lambda: _text(cache, entry, desk.config.max_text_bytes)), headers=_kept(entry))

    @app.get("/files/{agent}/{task}/{file}/sizes")
    async def sizes(agent: str, task: str, file: str):
        cache, entry = await stored(agent, task, file, "pdf")
        return JSONResponse(await read(lambda: pdf_sizes(cache.pdf(entry))), headers=_kept(entry))

    @app.get("/files/{agent}/{task}/{file}/pages/{number}")
    async def pdf_page(agent: str, task: str, file: str, number: int):
        cache, entry = await stored(agent, task, file, "pdf")

        def draw() -> bytes:
            data = cache.pdf(entry)
            if not 0 <= number < len(pdf_sizes(data)):
                raise HTTPException(404, "The PDF has no such page")
            return _jpeg(pdf_page_image(data, number, desk.config.image_max_width), quality=80)
        async with drawing:
            return Response(await read(draw), media_type="image/jpeg", headers=_kept(entry))

    # ---- what the person decides

    async def decide(request: PagesRequest, decision: Decision) -> None:
        await desk.ask(request.agent, lambda pages: pages.decide(dict.fromkeys(pages.by_ids(request.ids), decision)))
        desk.tell()

    @app.post("/api/accept", status_code=204)
    async def accept(request: PagesRequest):
        # A capture that is under way would replace what the person keeps
        await desk.window.skip(desk.under_way(request.agent, request.ids))
        await decide(request, "accept")

    @app.post("/api/flag", status_code=204)
    async def flag(request: PagesRequest):
        await decide(request, "flag")

    @app.post("/api/clear", status_code=204)
    async def clear(request: PagesRequest):
        await decide(request, "clear")

    @app.post("/api/add")
    async def add(request: NewPage):
        page = await desk.ask(request.agent, lambda pages: pages.add(_known(pages, request.task), request.url))
        desk.tell()
        return {"id": page.id}

    @app.post("/api/store")
    async def store(agent: str, id: str, files: List[UploadFile]):
        """Those of a folder have their path from there as name, such as ``page_files/picture.png``."""
        [page] = await desk.ask(agent, lambda pages: [pages.meant(id, page) for page in pages.by_ids([id])])
        with tempfile.TemporaryDirectory() as directory:
            names, folder = {}, {}
            for number, file in enumerate(files):
                name = PurePosixPath(file.filename or "")
                path = Path(directory) / f"{number}{name.suffix.lower()}"
                path.write_bytes(await file.read())
                if len(name.parts) > 1:
                    folder[str(name)] = path
                else:
                    names[path] = str(name)
            capture = await read_files(list(names), folder, names)
            advice = hint(list(names), folder)
        await desk.window.skip(desk.under_way(agent, [id]))  # which would replace what the person stores
        await desk.ask(agent, lambda pages: pages.store(page, capture, confirmed=True))
        desk.tell()
        return {"hint": advice}

    # ---- captures

    @app.post("/api/capture", status_code=204)
    async def capture(request: PagesRequest):
        await desk.capture(request.agent, request.ids)

    @app.post("/api/capture/show", status_code=204)
    async def show(request: PagesRequest):
        for job in desk.under_way(request.agent, request.ids)[:1]:
            await desk.window.show(job)

    @app.post("/api/capture/skip", status_code=204)
    async def skip(request: PagesRequest):
        await desk.window.skip(desk.under_way(request.agent, request.ids))

    app.mount("/", _AppFiles(directory=STATIC_DIR, html=True), name="static")
    app.add_middleware(LocalRequestGuard, allowed_hosts=allowed_hosts)
    return app


# ------------------------------------------------------------------ running it


class _Server(uvicorn.Server):
    def __init__(self, config: uvicorn.Config, started: Callable[[], None]):
        super().__init__(config)
        self._started = started

    async def startup(self, sockets=None) -> None:
        await super().startup(sockets)
        self._started()

    async def shutdown(self, sockets=None) -> None:
        """Stop the server, which waits for every response to end, so also for the events that open pages listen to."""
        await self.config.app.state.desk.close()
        await super().shutdown(sockets)


def serve(cache_dir: Path, answers_dir: Path, start: str, host: str = "127.0.0.1", port: Optional[int] = None,
          open_browser: bool = True, command: Sequence[str] = ()) -> None:
    """Run the app until it is interrupted, at ``port``, or at :data:`PORT` or else any other port that is free.

    ``command`` is the one that has been run, without a port.
    Raises ``OSError`` if ``port`` is not free.
    """
    wildcard = host in ("0.0.0.0", "::")
    listening = _listen(host, port)
    address = "127.0.0.1" if wildcard else f"[{host}]" if ":" in host else host
    port = listening.getsockname()[1]
    url = f"http://{address}:{port}"
    again = shlex.join([*command, *(["--port", str(port)] if port != PORT else [])])  # so that open pages find it

    def started() -> None:
        print(f"The app is at {url}\nPress Ctrl+C to stop it.", flush=True)
        if open_browser:  # in a thread, since some browsers let the caller wait until they are closed
            threading.Thread(target=_open_browser, args=[url], daemon=True).start()

    app = create_app(cache_dir, answers_dir, start, [*LOOPBACK_HOSTS, ANY_ADDRESS if wildcard else host], again)
    try:
        _Server(uvicorn.Config(app, log_level="warning"), started).run(sockets=[listening])
    except KeyboardInterrupt:  # Ctrl+C, which uvicorn passes on once the server has stopped
        pass


PORT = 8642


def _open_browser(url: str) -> None:
    """Show the app in the person's browser, unless that is one for the terminal, which could not show it."""
    try:
        browser = webbrowser.get()
    except webbrowser.Error:
        return
    if browser.basename not in ("elinks", "links", "lynx", "w3m", "www-browser"):
        browser.open(url)


def _listen(host: str, port: Optional[int]) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    for candidate in (PORT, 0) if port is None else (port,):
        listening = socket.socket(family, socket.SOCK_STREAM)
        if os.name != "nt":  # so that the port of an app that has just ended is free; on Windows, it is anyway
            listening.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listening.bind((host, candidate))
            return listening
        except OSError:
            listening.close()
            if candidate != PORT or port is not None:
                raise
    raise AssertionError("unreachable")
