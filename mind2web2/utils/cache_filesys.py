"""The page cache of one task: what was captured of every page that matters to it.

::

    <task_dir>/
    ├── index.json      # {"<page key>": {"url": ..., "type": ..., ...}, ...}
    ├── <file>.txt      # a web page's text, as Markdown
    ├── <file>.jpg      # a web page's screenshot
    └── <file>.pdf      # a PDF

``index.json`` has one :class:`Entry` per page, under the identity that every
spelling of the page's URL shares (:func:`~mind2web2.utils.url_tools.page_key`).
Content files are named by a digest of the page's content.

The crawler, evaluation runs, and people who review the pages can work on one
task at the same time.  A change is applied to the index as it is on disk,
under a lock, and replaces the file atomically, and a lookup reads the index
again if it has changed since.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import secrets
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterator, List, Literal, NamedTuple, Optional, Sequence, Tuple

from PIL import Image

from .url_tools import page_key, web_url

try:
    import fcntl
except ImportError:  # Windows: changes exclude each other only within one CacheFileSys
    fcntl = None

INDEX_FILE = "index.json"
_EXTENSIONS = {"web": (".txt", ".jpg"), "pdf": (".pdf",)}

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Entry:
    """What a task's cache knows about one page."""

    url: str
    """The URL that was captured, or that is to be captured."""
    type: Literal["web", "pdf", "failed", "pending"]
    """``web`` or ``pdf`` for a stored page, ``failed`` if capturing it failed, and ``pending`` if a person asked for
    it to be captured, which evaluation treats like a page without an entry."""
    file: str = ""
    """The name of a stored page's files, without extension."""
    final_url: str = ""
    """The URL that a stored page's capture was redirected to, if that names another page."""
    time: str = ""
    """When the entry was made (ISO 8601, UTC); empty for pages stored before entries recorded it."""
    reason: str = ""
    """Why the capture failed."""
    blocked: bool = False
    """Whether it failed because the site refused the automated browser, so that a person may still capture the page."""
    attempts: int = 0
    """How many captures have failed in a row."""
    review: str = ""
    """What a person decided about this capture (see :mod:`mind2web2.review`); evaluation ignores it."""

    @property
    def stored(self) -> bool:
        return self.type in _EXTENSIONS

    @property
    def version(self) -> str:
        """Differs between two entries of a page if the judge could see a difference."""
        return self.file or self.type


class _Index(NamedTuple):
    file_state: Optional[Tuple[int, int, int]]  # tells whether index.json has been replaced; None if there is none
    entries: Dict[str, Entry]
    redirected: Dict[str, Entry]  # stored pages by the key of their final URL


class CacheFileSys:
    """The page cache in ``task_dir``, which is created when something is stored.

    Raises ``ValueError`` if ``index.json`` exists but cannot be read, rather
    than starting over and dropping what it records.
    """

    def __init__(self, task_dir: str | Path):
        self.task_dir = Path(task_dir)
        self.index_file = self.task_dir / INDEX_FILE
        self._lock = threading.Lock()
        self._index = _Index(None, {}, {})
        self._read()

    # ------------------------------------------------------------------ lookup

    def lookup(self, url: str) -> Optional[Entry]:
        """What evaluation uses for ``url``: a stored page, or else the failure to capture it.

        The stored page is the one captured for ``url``, or else one whose
        capture was redirected to ``url``.  ``None`` means that the page is
        still to be captured.
        """
        index, key = self._read(), page_key(url)
        entry = index.entries.get(key)
        for page in (entry, index.redirected.get(key)):
            if page is not None and page.stored:
                if all(path.exists() for path in self.files(page)):
                    return page
                if self._read() is not index:  # the page has just been captured again
                    return self.lookup(url)
                logger.warning("The cached files of %s are missing from %s", page.url, self.task_dir)
        return entry if entry is not None and entry.type == "failed" else None

    def entry(self, url: str) -> Optional[Entry]:
        """The entry of ``url`` itself, whatever its type."""
        return self._read().entries.get(page_key(url))

    def entries(self) -> List[Entry]:
        return list(self._read().entries.values())

    # ------------------------------------------------------------------ content

    def text(self, entry: Entry) -> str:
        """The text of a stored web page."""
        return self._path(entry, ".txt").read_text(encoding="utf-8")

    def screenshot(self, entry: Entry) -> bytes:
        """The screenshot of a stored web page, a JPEG."""
        return self._path(entry, ".jpg").read_bytes()

    def pdf(self, entry: Entry) -> bytes:
        return self._path(entry, ".pdf").read_bytes()

    def files(self, entry: Entry) -> List[Path]:
        """The files of a stored page: its text and its screenshot, or the PDF."""
        return [self._path(entry, extension) for extension in _EXTENSIONS.get(entry.type, ())]

    # ------------------------------------------------------------------ changes

    def put_web(self, url: str, text: str, *screenshot: bytes, final_url: Optional[str] = None) -> Entry:
        """Store a web page for ``url``, in place of what its entry held.

        ``screenshot`` is one image, or several that show the page from top to
        bottom, and ``final_url`` the URL that the page was served at, after
        redirects.  Raises ``ValueError`` if an image cannot be read.
        """
        files = {".txt": text.encode("utf-8", errors="replace"), ".jpg": _to_jpeg(screenshot)}
        return self._store("web", url, files, final_url)

    def put_pdf(self, url: str, data: bytes, final_url: Optional[str] = None) -> Entry:
        """Store a PDF for ``url``, as :meth:`put_web` stores a web page."""
        return self._store("pdf", url, {".pdf": data}, final_url)

    def record_failure(self, url: str, reason: str, *, blocked: bool = False) -> Entry:
        """Record that ``url`` could not be captured, unless its page has been stored meanwhile; returns its entry."""
        with self._changing() as entries:
            key = page_key(url)
            previous = entries.get(key)
            if previous is not None and previous.stored and all(p.exists() for p in self.files(previous)):
                return previous
            attempts = previous.attempts + 1 if previous is not None else 1
            entries[key] = Entry(url, "failed", time=_now(), reason=reason, blocked=blocked, attempts=attempts)
            return entries[key]

    def set_pending(self, url: str) -> Entry:
        """List the page of ``url`` as one to capture, deleting what is stored for it."""
        with self._changing() as entries:
            entries[page_key(url)] = Entry(url, "pending", time=_now())
            return entries[page_key(url)]

    def set_review(self, url: str, review: str) -> Entry:
        """Record what a person decided about the entry of ``url``; raises ``KeyError`` if there is none."""
        with self._changing() as entries:
            entries[page_key(url)] = replace(entries[page_key(url)], review=review)
            return entries[page_key(url)]

    def rename(self, url: str, new_url: str) -> Entry:
        """Move the entry of ``url`` to ``new_url``; without a stored page, ``new_url`` becomes pending.

        Raises ``KeyError`` if ``url`` has no entry, and ``ValueError`` if
        another page has the entry of ``new_url``.
        """
        with self._changing() as entries:
            entry = entries.pop(page_key(url))
            if page_key(new_url) in entries:
                raise ValueError(f"{new_url} already has an entry")
            entries[page_key(new_url)] = (replace(entry, url=new_url) if entry.stored
                                          else Entry(new_url, "pending", time=_now()))
            return entries[page_key(new_url)]

    def remove(self, url: str) -> bool:
        """Delete the entry of ``url`` with its files; returns whether there was one."""
        with self._changing() as entries:
            return entries.pop(page_key(url), None) is not None

    # ------------------------------------------------------------------ internals

    def _store(self, content_type: Literal["web", "pdf"], url: str, files: Dict[str, bytes],
               final_url: Optional[str]) -> Entry:
        digest = hashlib.sha256(b"".join(hashlib.sha256(content).digest() for content in files.values()))
        entry = Entry(url, content_type, file=digest.hexdigest()[:32], final_url=_redirect(url, final_url), time=_now())
        with self._changing() as entries:
            for extension, content in files.items():
                _write(self._path(entry, extension), content)
            entries[page_key(url)] = entry
        return entry

    def _path(self, entry: Entry, extension: str) -> Path:
        return self.task_dir / (entry.file + extension)

    def _read(self) -> _Index:
        """The index as it is on disk."""
        try:
            stat = os.stat(self.index_file)
            state = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
        except FileNotFoundError:
            state = None
        if state != self._index.file_state:
            entries = self._parse() if state is not None else {}
            redirected = {page_key(e.final_url): e for e in entries.values() if e.stored and e.final_url}
            self._index = _Index(state, entries, redirected)  # replaced as a whole, for the threads reading it
        return self._index

    def _parse(self) -> Dict[str, Entry]:
        entries: Dict[str, Entry] = {}
        try:
            for key, value in json.loads(self.index_file.read_text(encoding="utf-8")).items():
                entry = _entry_of_old_index(key, value) if isinstance(value, str) else Entry(**value)
                entries.setdefault(page_key(entry.url), entry)
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            raise ValueError(f"Cannot read {self.index_file} ({exc}); restore it, or delete it to start the "
                             f"task's cache over") from exc
        return entries

    @contextmanager
    def _changing(self) -> Iterator[Dict[str, Entry]]:
        """The entries on disk, to be changed inside the ``with`` block and written back at its end.

        No other thread or process changes the task meanwhile.  Files that no
        entry refers to any more are deleted.  An exception discards the change.
        """
        with self._exclusive():
            before = self._read().entries
            entries = dict(before)
            yield entries
            if entries == before:
                return
            index = {key: {name: value for name, value in asdict(entry).items() if value}
                     for key, entry in entries.items()}
            _write(self.index_file, json.dumps(index, indent=2, ensure_ascii=False).encode("utf-8", errors="replace"))
            kept = {path for entry in entries.values() for path in self.files(entry)}
            for path in {path for entry in before.values() for path in self.files(entry)} - kept:
                path.unlink(missing_ok=True)

    @contextmanager
    def _exclusive(self) -> Iterator[None]:
        with self._lock:
            self.task_dir.mkdir(parents=True, exist_ok=True)
            if fcntl is None:
                yield
                return
            directory = os.open(self.task_dir, os.O_RDONLY)
            try:
                fcntl.flock(directory, fcntl.LOCK_EX)
                yield
            finally:
                os.close(directory)  # which releases the lock


def _entry_of_old_index(key: str, content_type: str) -> Entry:
    """The entry of a page in an index of the earlier format, which maps percent-decoded URLs to content types."""
    if content_type not in _EXTENSIONS:
        raise ValueError(f"unknown content type {content_type!r}")
    url = key.replace("%", "%25").replace("#", "%23")
    return Entry(url, content_type, file=hashlib.md5(key.encode("utf-8")).hexdigest())


def _redirect(url: str, final_url: Optional[str]) -> str:
    """``final_url`` if it is the URL of another page than ``url``, else an empty string."""
    try:
        return web_url(final_url or "") if page_key(final_url or "") != page_key(url) else ""
    except ValueError:  # not the URL of a web page, such as about:blank
        return ""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _write(path: Path, data: bytes) -> None:
    """Replace the file ``path`` atomically."""
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    try:
        with open(temporary, "xb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _to_jpeg(parts: Sequence[bytes]) -> bytes:
    """Images one below the other as a JPEG, with transparency on white."""
    try:
        images = [Image.open(io.BytesIO(part)).convert("RGBA") for part in parts]
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError(f"The screenshot cannot be read: {exc}") from exc
    picture = Image.new("RGB", (max(image.width for image in images), sum(image.height for image in images)), "white")
    top = 0
    for image in images:
        picture.paste(image, (0, top), mask=image)
        top += image.height
    buffer = io.BytesIO()
    picture.save(buffer, format="JPEG", quality=85, optimize=True)
    return buffer.getvalue()
