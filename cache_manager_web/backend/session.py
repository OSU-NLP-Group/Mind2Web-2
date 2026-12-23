"""What a running Cache Manager keeps in memory: the loaded cache folder, the captures under way, and who listens.

Everything a reviewer changes is in the tasks' caches
(:class:`~mind2web2.utils.cache_filesys.CacheFileSys`), including what they
decided about a page (``Entry.review``), so nothing is lost when the server stops,
and changes that an evaluation or a crawl makes meanwhile show up here.
"""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

from mind2web2.utils.cache_filesys import CacheFileSys, Entry

from .issues import Issue, issue_in_text

logger = logging.getLogger(__name__)

# Values of Entry.review
OK = "ok"  # a person accepted the page as it is
FIXED = "fixed"  # a person captured or uploaded it
RECAPTURED = "recaptured"  # a batch captured it, and a person still has to look at it
FLAGGED = "flagged"  # a person wants it captured again
SETTLED = (OK, FIXED)


class Folder:
    """An agent's cache folder: the page cache of every task that has one."""

    def __init__(self, path: Path, previous: Optional[Folder] = None):
        """Open the caches in ``path``; what ``previous`` found in the texts of pages is not looked for again."""
        self.path = path
        self.agent = path.name
        self.tasks: Dict[str, CacheFileSys] = {}
        directories = sorted(directory for directory in path.iterdir() if directory.is_dir())
        self.directories = len(directories)
        for directory in directories:
            try:
                cache = CacheFileSys(directory)
            except ValueError as exc:
                logger.warning("Task %s is left out: %s", directory.name, exc)
                continue
            if cache.entries():
                self.tasks[directory.name] = cache
        # A page's files never change, so the issue found in its text is kept by their name
        self._issues_in_text: Dict[Tuple[Path, str], Optional[Issue]] = previous._issues_in_text if previous else {}

    def pages(self) -> Iterator[Tuple[str, Entry]]:
        for task_id, cache in self.tasks.items():
            for entry in cache.entries():
                yield task_id, entry

    def issue(self, task_id: str, entry: Entry) -> Optional[Issue]:
        """What is wrong with a page, if anything."""
        if entry.type == "pending":
            return Issue("definite", ["not captured yet"])
        reasons = [f"capture failed: {entry.reason}"] if entry.type == "failed" else []
        if entry.review == FLAGGED:
            reasons.append("flagged")
        found = self._issue_in_text(self.tasks[task_id], entry) if entry.type == "web" else None
        if reasons:
            return Issue("definite", reasons + (found.reasons if found else []))
        return found

    def needs_capture(self, task_id: str, entry: Entry) -> bool:
        """Whether a batch captures the page: a definite issue that nobody has dealt with, and no PDF."""
        if entry.type == "pdf" or entry.review not in ("", FLAGGED):
            return False
        issue = self.issue(task_id, entry)
        return issue is not None and issue.severity == "definite"

    def _issue_in_text(self, cache: CacheFileSys, entry: Entry) -> Optional[Issue]:
        key = (cache.task_dir, entry.file)
        if key not in self._issues_in_text:
            try:
                self._issues_in_text[key] = issue_in_text(cache.text(entry))
            except OSError as exc:
                return Issue("definite", [f"its text cannot be read: {exc}"])
        return self._issues_in_text[key]


class Session:
    """The state of one Cache Manager server."""

    def __init__(self, answers_dir: Optional[Path] = None):
        self.answers_dir = answers_dir  # None: "answers" next to the directory that holds the loaded folder
        self.folder: Optional[Folder] = None
        self.target: Optional[Tuple[str, str]] = None  # the task and URL of the page selected for a capture by hand
        self.batch: List[Tuple[str, str]] = []  # the task and URL of each page the batch still has to capture
        self.batch_total = 0
        self._subscribers: Set[asyncio.Queue] = set()

    # ------------------------------------------------------------------ batch

    def start_batch(self) -> int:
        """Queue every page that needs a capture, in place of any other batch; returns their number."""
        self.batch = [(task_id, entry.url) for task_id, entry in self.folder.pages()
                      if self.folder.needs_capture(task_id, entry)]
        self.batch_total = len(self.batch)
        if self.batch:
            self.publish("batch_started", total=self.batch_total)
        return self.batch_total

    def stop_batch(self) -> None:
        self.batch, self.batch_total = [], 0
        self.publish("batch_stopped")

    def batch_status(self) -> Dict[str, Any]:
        if not self.batch:
            return {"active": False}
        task_id, url = self.batch[0]
        return {"active": True, "total": self.batch_total, "completed": self.batch_total - len(self.batch),
                "remaining": len(self.batch), "current": {"task_id": task_id, "url": url}}

    def advance_batch(self, done: Optional[Tuple[str, str]] = None) -> None:
        """Move the batch past ``done``, if that is the page it waits for, and past pages that need no capture any more.

        A queued page stops needing one when it is captured, accepted, renamed,
        or deleted by hand.  That is checked when the batch gets to it, so a page
        that needs a capture again by then keeps its place.
        """
        remaining = len(self.batch)
        if self.batch and self.batch[0] == done:
            del self.batch[0]
        while self.batch:
            task_id, url = self.batch[0]
            entry = self.folder.tasks[task_id].entry(url)
            if entry is not None and self.folder.needs_capture(task_id, entry):
                break
            del self.batch[0]
        if len(self.batch) == remaining:
            return
        if self.batch:
            self.publish("batch_progress", total=self.batch_total, completed=self.batch_total - len(self.batch))
        else:
            self.publish("batch_complete", total=self.batch_total, completed=self.batch_total)

    # ------------------------------------------------------------------ events

    def publish(self, event: str, **data: Any) -> None:
        """Send an event to every open Cache Manager page."""
        self._send(json.dumps({"type": event, **data}))

    def end_events(self) -> None:
        """End the event stream of every open page."""
        self._send(None)

    def _send(self, message: Optional[str]) -> None:
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:  # a page that stopped reading
                self._subscribers.discard(queue)

    async def events(self):
        """The events from now on as a Server-Sent Events stream, with a comment every 30 seconds to keep it open."""
        queue: asyncio.Queue = asyncio.Queue(maxsize=64)
        self._subscribers.add(queue)
        try:
            yield ": connected\n\n"
            while True:
                try:
                    message = await asyncio.wait_for(queue.get(), timeout=30)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if message is None:
                    return
                yield f"data: {message}\n\n"
        finally:
            self._subscribers.discard(queue)
