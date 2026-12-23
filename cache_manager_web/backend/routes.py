"""The HTTP API that the Cache Manager's page and the Chrome extension use.

A URL in a request may be any spelling of the page's URL (``page_key``).
Requests are handled one at a time on the event loop, except where converting
or rendering a page takes long.
"""
from __future__ import annotations

import asyncio
import base64
import logging
import re
import tempfile
from pathlib import Path
from typing import Annotated, List, Optional, Tuple

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel

from mind2web2.submission import list_answer_files
from mind2web2.utils.cache_filesys import CacheFileSys, Entry
from mind2web2.utils.page_info_retrieval import BatchBrowserManager, BrowserNotInstalled, html_to_markdown
from mind2web2.utils.pdf import is_pdf
from mind2web2.utils.url_tools import web_url

from .session import FIXED, FLAGGED, OK, RECAPTURED, SETTLED, Folder, Session

logger = logging.getLogger(__name__)

_SITE_AND_PATH_RE = re.compile(r"(?:https?://)?(?:www\.)?([^/?#]*)(.*)", re.IGNORECASE | re.DOTALL)


def _session(request: Request) -> Session:
    return request.app.state.session


CurrentSession = Annotated[Session, Depends(_session)]
router = APIRouter(prefix="/api")


def _task(session: Session, task_id: str) -> CacheFileSys:
    if session.folder is None:
        raise HTTPException(400, "No cache folder is loaded")
    if task_id not in session.folder.tasks:
        raise HTTPException(404, f"Task not found: {task_id}")
    return session.folder.tasks[task_id]


def _entry(session: Session, task_id: str, url: str) -> Tuple[CacheFileSys, Entry]:
    cache = _task(session, task_id)
    entry = cache.entry(url)
    if entry is None:
        raise HTTPException(404, f"URL not found: {url}")
    return cache, entry


def _new_url(url: str) -> str:
    """``url``, entered by a person, in the form to open."""
    try:
        return web_url(url)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


# ------------------------------------------------------------------ the loaded folder


class LoadRequest(BaseModel):
    path: str


@router.get("/status")
async def status(session: CurrentSession):
    if session.folder is None:
        return {"loaded": False}
    return {"loaded": True, "agent_name": session.folder.agent, "agent_path": str(session.folder.path)}


@router.post("/load")
async def load(request: LoadRequest, session: CurrentSession):
    """Load an agent's cache folder and look for issues in its pages; the loaded folder stays if that fails.

    Loading the same folder again finds new tasks, and keeps a running batch.
    """
    path = Path(request.path).expanduser().resolve()
    if not path.is_dir():
        raise HTTPException(400, f"Not a directory: {request.path}")
    try:
        folder = await asyncio.to_thread(Folder, path, session.folder)
        overview = await asyncio.to_thread(_overview, folder)  # which reads the text of every page not seen before
    except OSError as exc:
        raise HTTPException(500, f"Cannot read {path}: {exc}") from exc
    if session.folder is None or session.folder.path != path:
        session.target = None
        if session.batch:
            session.stop_batch()
    session.folder = folder
    return {"agent_name": folder.agent, "agent_path": str(path), "loaded_tasks": len(folder.tasks),
            "total_tasks": folder.directories, **overview}


@router.get("/tasks")
async def tasks(session: CurrentSession):
    if session.folder is None:
        raise HTTPException(400, "No cache folder is loaded")
    return _overview(session.folder)


def _overview(folder: Folder) -> dict:
    """Every task with its counts, and every issue."""
    rows, issues = [], []
    for task_id, cache in folder.tasks.items():
        entries = cache.entries()
        found = [(entry, issue) for entry in entries if (issue := folder.issue(task_id, entry)) is not None]
        types = [entry.type for entry in entries]
        rows.append({
            "task_id": task_id, "total_urls": len(entries), "web_urls": types.count("web"),
            "pdf_urls": types.count("pdf"), "failed_urls": types.count("failed"),
            "pending_urls": types.count("pending"), "issue_count": len(found),
            "issue_severity": min((issue.severity for _, issue in found), default=""),  # "definite" before "possible"
            "issue_reviewed_count": sum(entry.review in SETTLED for entry, _ in found),
        })
        issues += [{"task_id": task_id, "url": entry.url, "severity": issue.severity} for entry, issue in found]
    return {"tasks": rows, "issues": issues}


@router.get("/tasks/{task_id}/urls")
async def urls(task_id: str, session: CurrentSession):
    """The pages of a task, by site and path."""
    rows = []
    for entry in _task(session, task_id).entries():
        issue = session.folder.issue(task_id, entry)
        site, path = _SITE_AND_PATH_RE.fullmatch(entry.url).groups()
        rows.append({
            "url": entry.url, "content_type": entry.type, "version": entry.version, "domain": site,
            "path": path or "/", "final_url": entry.final_url, "time": entry.time,
            "issues": issue.reasons if issue else [], "severity": issue.severity if issue else "",
            "reviewed": "" if entry.review == FLAGGED else entry.review,
            "failure": {"reason": entry.reason, "blocked": entry.blocked, "attempts": entry.attempts}
                       if entry.type == "failed" else None,
        })
    return {"urls": sorted(rows, key=lambda row: (row["domain"].lower(), row["path"].lower()))}


@router.get("/content/{task_id}/{part}")
async def content(task_id: str, part: str, url: str, session: CurrentSession):
    """The ``text`` or ``screenshot`` of a web page, or the ``pdf``, as it is stored."""
    cache, entry = _entry(session, task_id, url)
    parts = {"web": {"text": (cache.text, "text/plain"), "screenshot": (cache.screenshot, "image/jpeg")},
             "pdf": {"pdf": (cache.pdf, "application/pdf")}}
    if part not in parts.get(entry.type, {}):
        raise HTTPException(404, f"No {part} is stored for {url}")
    read, media_type = parts[entry.type][part]
    try:
        data = read(entry)
    except OSError as exc:
        raise HTTPException(404, f"The {part} of {url} cannot be read: {exc}") from exc
    return Response(data, media_type=media_type, headers={"Cache-Control": "no-store"})


@router.get("/answers/{task_id}")
async def answers(task_id: str, session: CurrentSession):
    """The answers to a task, from ``<answers>/<agent>/<task_id>/``."""
    _task(session, task_id)
    root = session.answers_dir or session.folder.path.parent.parent / "answers"
    files = list_answer_files(root / session.folder.agent / task_id)
    return {"files": [{"name": file.path.name, "content": file.path.read_text(encoding="utf-8", errors="replace")}
                      for file in files]}


# ------------------------------------------------------------------ what a reviewer decides


class PageRequest(BaseModel):
    url: str


class RenameRequest(BaseModel):
    old_url: str
    new_url: str


@router.post("/review/{task_id}")
async def accept(task_id: str, request: PageRequest, session: CurrentSession):
    """Accept a page as it is."""
    cache, entry = _entry(session, task_id, request.url)
    cache.set_review(entry.url, OK)
    session.advance_batch()
    return {"ok": True}


@router.post("/flag/{task_id}")
async def flag(task_id: str, request: PageRequest, session: CurrentSession):
    """Mark a page to be captured again; evaluation uses what is stored until then."""
    cache, entry = _entry(session, task_id, request.url)
    cache.set_review(entry.url, FLAGGED)
    return {"ok": True}


@router.post("/reset/{task_id}")
async def reset(task_id: str, request: PageRequest, session: CurrentSession):
    """Delete a page's content, or the record of its failed capture, and list it as pending."""
    cache, entry = _entry(session, task_id, request.url)
    if entry.type == "pending":
        raise HTTPException(409, f"Nothing is stored for {entry.url}")
    cache.set_pending(entry.url)
    return {"ok": True}


@router.post("/urls/{task_id}")
async def add(task_id: str, request: PageRequest, session: CurrentSession):
    """Add a page to a task as pending."""
    cache, url = _task(session, task_id), _new_url(request.url)
    if (existing := cache.entry(url)) is not None:
        raise HTTPException(409, f"The task already has this page, as {existing.url}")
    cache.set_pending(url)
    return {"ok": True, "url": url}


@router.post("/urls/{task_id}/rename")
async def rename(task_id: str, request: RenameRequest, session: CurrentSession):
    """Change a page's URL; a stored page moves with it, and without one the new URL is pending."""
    cache, entry = _entry(session, task_id, request.old_url)
    try:
        renamed = cache.rename(entry.url, _new_url(request.new_url))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    session.advance_batch()
    return {"ok": True, "url": renamed.url}


@router.delete("/urls/{task_id}")
async def delete(task_id: str, url: str, session: CurrentSession):
    cache, entry = _entry(session, task_id, url)
    cache.remove(entry.url)
    session.advance_batch()
    return {"ok": True}


# ------------------------------------------------------------------ captures


class TargetRequest(BaseModel):
    task_id: str
    url: str


class CaptureRequest(BaseModel):
    task_id: str
    url: str
    screenshot: List[str]  # base64 images of the page from top to bottom
    html: str  # converted to text as the crawler converts it
    actual_url: Optional[str] = None  # where the tab ended after redirects
    visible_part_only: bool = False  # a screenshot of the whole page could not be taken
    batch: bool = False


@router.post("/capture/target")
async def set_target(request: TargetRequest, session: CurrentSession):
    """Select the page that the next capture by hand is for."""
    _, entry = _entry(session, request.task_id, request.url)
    session.target = request.task_id, entry.url
    return {"ok": True}


@router.get("/capture/target")
async def get_target(session: CurrentSession):
    if session.target is None:
        return {"active": False}
    task_id, url = session.target
    return {"active": True, "task_id": task_id, "url": url}


@router.post("/capture")
async def capture(request: CaptureRequest, session: CurrentSession):
    """Store a page that the extension captured.

    It counts as fixed if a person captured it, and is left for a person to look
    at if a batch did.  A page without text, or without a screenshot of the whole
    page, is stored but stays a definite issue, and the answer has a
    ``warning`` that says why.
    """
    cache, entry = _entry(session, request.task_id, request.url)
    text = await asyncio.to_thread(html_to_markdown, request.html)
    if request.batch:
        _expect(session, request.task_id, entry.url)
    try:
        screenshot = [base64.b64decode(part, validate=True) for part in request.screenshot]
        entry = await asyncio.to_thread(cache.put_web, entry.url, text, *screenshot, final_url=request.actual_url)
    except ValueError as exc:
        raise HTTPException(422, f"The screenshot cannot be read: {exc}") from exc
    warnings = []
    if request.visible_part_only:
        warnings.append("the screenshot shows only the visible part of the page, since one of the whole page failed; "
                        "capture it again")
    if not text.strip() and not request.batch:
        warnings.append("the page has no text; capture it again once it shows its content")
    review = FLAGGED if request.visible_part_only else RECAPTURED if request.batch else FIXED if text.strip() else ""
    return _captured(session, cache, request.task_id, entry, review, request.batch, "; ".join(warnings))


@router.post("/upload-pdf/{task_id}")
async def upload_pdf(task_id: str, url: str, session: CurrentSession, file: UploadFile = File(...),
                     batch: bool = False, actual_url: Optional[str] = None):
    """Store a PDF for a page, uploaded by a person or by the extension."""
    cache, entry = _entry(session, task_id, url)
    data = await file.read()
    if not is_pdf(data):
        raise HTTPException(422, "Not a PDF")
    if batch:
        _expect(session, task_id, entry.url)
    entry = await asyncio.to_thread(cache.put_pdf, entry.url, data, actual_url)
    return _captured(session, cache, task_id, entry, RECAPTURED if batch else FIXED, batch)


@router.post("/upload-mhtml/{task_id}")
async def upload_mhtml(task_id: str, url: str, session: CurrentSession, file: UploadFile = File(...)):
    """Store a page saved as MHTML, as a headless browser shows it."""
    cache, entry = _entry(session, task_id, url)
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "page.mhtml"
        path.write_bytes(await file.read())
        try:
            async with BatchBrowserManager(max_retries=1) as browser:
                page = await browser.capture(path.as_uri(), logger)
        except BrowserNotInstalled as exc:
            raise HTTPException(503, str(exc)) from exc
    if not page.ok or not page.text.strip():
        raise HTTPException(422, f"The file shows no page to store ({page.error or 'it has no text'})")
    entry = await asyncio.to_thread(cache.put_web, entry.url, page.text, *page.screenshot)
    return _captured(session, cache, task_id, entry, FIXED)


def _expect(session: Session, task_id: str, url: str) -> None:
    """Refuse what the batch does with a page that it no longer waits for, for example since a person captured it."""
    if session.batch[:1] != [(task_id, url)]:
        raise HTTPException(409, f"The batch does not wait for {url}; nothing was stored")


def _captured(session: Session, cache: CacheFileSys, task_id: str, entry: Entry, review: str, batch: bool = False,
              warning: str = "") -> dict:
    """Finish the capture of a page: record its review state, tell the open pages, and move the batch on."""
    if review:
        cache.set_review(entry.url, review)
    result = {"url": entry.url, **({"warning": warning} if warning else {})}
    session.publish("capture_complete", task_id=task_id, **result)
    session.advance_batch((task_id, entry.url) if batch else None)
    return {"ok": True, **result}


# ------------------------------------------------------------------ batch captures


class CaptchaRequest(BaseModel):
    type: str


@router.post("/capture/batch/start")
async def start_batch(session: CurrentSession):
    """Queue every page that needs a capture; the extension then captures one after another."""
    if session.folder is None:
        raise HTTPException(400, "No cache folder is loaded")
    return {"total": session.start_batch()}


@router.get("/capture/batch/status")
async def batch_status(session: CurrentSession):
    return session.batch_status()


@router.post("/capture/batch/skip")
async def skip(request: TargetRequest, session: CurrentSession):
    """Go on without the page that the batch waits for."""
    _expect(session, request.task_id, request.url)
    session.advance_batch((request.task_id, request.url))
    return {"ok": True}


@router.post("/capture/batch/stop")
async def stop_batch(session: CurrentSession):
    session.stop_batch()
    return {"ok": True}


@router.post("/capture/batch/captcha")
async def captcha(request: CaptchaRequest, session: CurrentSession):
    """Tell the open pages that the batch waits for a person to solve a CAPTCHA."""
    session.publish("batch_captcha", captcha_type=request.type)
    return {"ok": True}


@router.get("/events")
async def events(session: CurrentSession):
    return StreamingResponse(session.events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
