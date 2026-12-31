"""``mind2web2 pages``: look at the captured pages of an agent, and fix them, from the command line.

The commands do what the app (``mind2web2 review``) does, for scripts and for
coding agents: none of them asks a question, each names pages by a short ID that
always stands for the same page, ``--json`` prints data instead of text, and the
exit status says whether it worked.  See :mod:`mind2web2.review` for what is
wrong with a page, and ``docs/page-review.md`` for the steps.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import logging
import sys
from pathlib import Path
from typing import Any, Callable, Iterable, List, Optional, Set, Tuple

from patchright.async_api import Error as PlaywrightError

from . import _common
from ..capture_files import hint, read_files, with_folders
from ..capture_window import FAILED, SKIPPED, STORED, WAITING, CaptureWindow, Job, WindowError
from ..config import EvaluatorConfig
from ..crawl import capture_url
from ..pages import read_page
from ..review import AgentPages, CapturedPage, PageNotFound
from ..thumbnails import write_sheets
from ..utils.page_info_retrieval import BatchBrowserManager, BrowserNotInstalled, Capture

logger = logging.getLogger(__name__)

BEGINNING = 1500
"""How many characters of a page's text ``show`` prints without ``--text``."""

WORKFLOW = """\
to fix the pages of an agent:
  mind2web2 pages list my_agent                         the pages that need attention, with their IDs
  mind2web2 pages capture my_agent                      try all of them again
  mind2web2 pages capture my_agent --window             the rest in a browser window, where a person can pass checks
  mind2web2 pages show my_agent 1a2b3c4d                what was captured, and which passages cite the page
  mind2web2 pages accept my_agent 1a2b3c4d              keep a page as it is, for example if nobody can open it
  mind2web2 pages list my_agent --all --images sheets   look over all pages, in small pictures
"""


def register(subparsers) -> None:
    parser = subparsers.add_parser(
        "pages", help="List, look at, and fix captured pages from the command line.",
        description="Look at the pages that an agent's answers cite as they were captured, and fix those that the "
                    "evaluation could not use. Every command takes the agent's name, and names a page by its ID or by "
                    "any spelling of its URL.",
        epilog=WORKFLOW, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="action", required=True, metavar="<action>")

    def add(name: str, handler, summary: str, pages: Optional[str] = None, json_output: bool = True,
            ) -> argparse.ArgumentParser:
        command = commands.add_parser(name, help=summary, description=summary)
        _common.add_agent(command)
        if pages is not None:
            command.add_argument("page" if pages == "" else "pages", nargs=pages or None, metavar="page",
                                 help="ID or URL of a page, as 'pages list' prints them.")
        _common.add_cache_dir(command)
        _common.add_answers_dir(command)
        command.add_argument("--task", dest="tasks", action="append", metavar="TASK_ID",
                             help="Only pages of this task; repeat the option for several tasks.")
        if json_output:
            command.add_argument("--json", action="store_true", help="Print JSON.")
        command.set_defaults(run=run, handler=handler)
        return command

    command = add("list", _list, "List the pages that need attention, with what is wrong with them.")
    command.add_argument("--all", action="store_true", help="List every page, with its heading.")
    command.add_argument("--images", type=Path, metavar="DIR",
                         help="Write small pictures of the listed pages to this directory, several on a sheet and each "
                              "with its ID.")

    command = add("show", _show, "Show what was captured of a page, and the passages of the answers that cite it.", "")
    command.add_argument("--text", action="store_true", help="Print the whole text of the page, not only its beginning.")
    command.add_argument("--images", type=Path, metavar="DIR",
                         help="Write the pictures of the page to this directory, in parts that a model can read, as the "
                              "judge gets them.")

    command = add("capture", _capture, "Capture pages again: the given ones, or all that need attention.", "*")
    command.add_argument("--window", action="store_true",
                         help="Use a visible window of Google Chrome, where a person can pass a check or log in, and "
                              "tell what to capture. Pages that need nobody are captured by themselves.")
    command.add_argument("--wait", type=_common.positive_seconds, default=300.0, metavar="SECONDS",
                         help="How long a page may wait in the window while nobody does anything there (default: "
                              "%(default)s).")
    command.add_argument("--max-pages", type=_common.positive_int, default=5,
                         help="Pages open at once without --window (default: %(default)s).")

    command = add("store", _store, "Store files as the content of a page.", "")
    command.add_argument("files", nargs="+", type=Path, metavar="file",
                         help="A PDF; a page saved as .mhtml or .html, which is then rendered, with the folder of its "
                              "pictures and styles if there is one; or pictures of the page from top to bottom (.png, "
                              ".jpg), best with a file of its text (.md, .txt, or .html).")

    add("accept", _decide, "Keep pages as they are, although something seems wrong with them.", "+")
    add("flag", _decide, "Mark pages as wrong, so that they are captured again; they are used until then.", "+")
    add("clear", _decide, "Take back 'accept' or 'flag'.", "+")
    add("remove", _remove, "Delete what is stored for pages.", "+", json_output=False)
    command = add("add", _add, "List a page that is cited in a form that was not found, to capture it.")
    command.add_argument("url", help="URL of the page; --task names the task.")


def run(args: argparse.Namespace) -> int:
    pages = AgentPages(args.agent, args.cache_dir, args.answers_dir)
    if not _common.agent_exists(args):
        return 1
    try:
        for task_id in args.tasks or []:
            if task_id not in pages.task_ids():
                raise PageNotFound(f"{args.agent!r} has no answers to a task {task_id!r}, and no cache of it")
        return args.handler(args, pages)
    except (PageNotFound, ValueError, OSError, WindowError, BrowserNotInstalled) as exc:
        print(exc, file=sys.stderr)
        return 1
    except PlaywrightError as exc:
        print(f"The browser cannot be started: {exc}", file=sys.stderr)
        return 1


# ------------------------------------------------------------------ the commands


def _list(args: argparse.Namespace, pages: AgentPages) -> int:
    tasks = {task_id: pages.pages(task_id) for task_id in args.tasks or pages.task_ids()}
    everything = [page for listed in tasks.values() for page in listed]
    shown = [page for page in everything if args.all or page.needs_attention]
    sheets = {}
    if args.images is not None:
        stored = [page for page in shown if page.entry.stored]
        written = write_sheets(args.images, [
            (page.id if page.status == "ready" else f"{page.id}  {page.status}", pages.cache(page.task_id), page.entry)
            for page in stored])
        sheets = {page.id: str(sheet) for page, sheet in zip(stored, written)}
    if args.json:
        _print_json([_as_dict(page, pages) | ({} if args.images is None else {"sheet": sheets.get(page.id)})
                     for page in shown])
        return 0
    attention = sum(page.needs_attention for page in everything)
    print(f"{args.agent}: {_count(len(everything), 'page')} in {_count(len(tasks), 'task')}, "
          f"{attention or 'none'} of them {'needs' if attention == 1 else 'need'} attention")
    for task_id, listed in tasks.items():
        rows = [page for page in listed if page in shown]
        if rows:
            print(f"\n{task_id}")
            for page in rows:
                print(f"  {page.id}  {page.status:<8}  {page.url}")
                if about := _about(page, pages):
                    print(f"{'':22}{about}")
    if sheets:
        print("\nPictures: " + "\n          ".join(dict.fromkeys(sheets.values())))
    if attention:
        print(f"\nTo capture them again: mind2web2 pages capture {_common.agent_with_folders(args)}")
    elif not args.all:
        print("Problems are found by the text of a page. To look over all pages in small pictures: "
              f"mind2web2 pages list {_common.agent_with_folders(args)} --all --images <folder>")
    return 0


def _show(args: argparse.Namespace, pages: AgentPages) -> int:
    page = _one(_pages([args.page], args, pages))
    entry, cited = page.entry, pages.passages(page)
    view = (read_page(pages.cache(page.task_id), page.url, entry, EvaluatorConfig(), logger) if entry.stored else None)
    text = view.text.strip() if view is not None else ""
    part = text if args.text or len(text) <= BEGINNING else text[:BEGINNING]
    pictures = []
    if view is not None and args.images is not None:
        args.images.mkdir(parents=True, exist_ok=True)
        for number, image in enumerate(view.images, 1):
            pictures.append(args.images / f"{page.id}-{number:02}.jpg")
            pictures[-1].write_bytes(base64.b64decode(image))
    if args.json:
        _print_json({**_as_dict(page, pages), "pictures": [str(path) for path in pictures],
                     "passages": [{"answer": run, "line": passage.line.number, "above": passage.above,
                                   "text": passage.line.text} for run, found in cited.items() for passage in found],
                     "text": part if view is not None else None, "text_length": len(text)})
        return 0
    facts = {"Page": page.id, "Task": page.task_id, "URL": page.url, "Led to": entry.final_url,
             "Heading": pages.heading(page),
             "Status": page.status + (f" ({page.finding.message})" if page.finding else ""),
             "Captured": entry.time if entry.stored else "", "Tried": entry.time if entry.type == "failed" else "",
             "Files": "\n".join(_files(page, pages)), "Pictures": "\n".join(map(str, pictures))}
    for name, value in facts.items():
        if value:
            print(f"{name + ':':<10}" + str(value).replace("\n", "\n" + " " * 10))
    for run, found in cited.items():
        for passage in found:
            print(f"\nCited in answer_{run}.md, line {passage.line.number}"
                  + (f", under {' > '.join(passage.above)}" if passage.above else "") + f":\n  {passage.line.text}")
    if not cited:
        print("\nNo answer cites this page.")
    if view is not None:
        print(f"\nText ({len(text):,} characters" + (f", the first {len(part):,}; --text prints all" if part != text
                                                     else "") + f"):\n{part}")
    return 0


def _capture(args: argparse.Namespace, pages: AgentPages) -> int:
    chosen = _pages(args.pages, args, pages) if args.pages else [
        page for task_id in args.tasks or pages.task_ids() for page in pages.pages(task_id) if page.needs_attention]
    if not chosen:
        print("[]" if args.json else "No page needs attention.")
        return 0

    def report(page: CapturedPage, word: str, message: str = "") -> None:
        if not args.json:
            print(f"{word:<8}  {page.id}  {page.url}" + (f"  ({message})" if message else ""), flush=True)

    if args.window:
        captured, in_vain = asyncio.run(_capture_in_window(chosen, pages, args.wait, report))
        advice = "" if not in_vain else (
            f" {_count(in_vain, 'page')} waited {args.wait:.0f} seconds for a person in vain; --wait changes that.")
    else:
        captured = asyncio.run(_capture_without_window(chosen, pages, args.max_pages, report))
        advice = " To capture them where a person can help: add --window"
    now = pages.now(chosen)  # one may stand for another by now
    after = {page.id: page for page in now}
    done = {page.id for before, page in zip(chosen, now) if before.id in captured}
    left = [page for page in after.values() if page.needs_attention]
    as_before = after.keys() - done - {page.id for page in left}
    if args.json:
        _print_json([{**_as_dict(page, pages), "captured": page.id in done} for page in after.values()])
    elif not left and not as_before:
        print(f"Captured {_count(len(after), 'page')}; none needs attention any more.")
    else:
        parts = [f"Captured {len(done)} of {_count(len(after), 'page')}"]
        if left:
            parts.append(f"{len(left)} still {'needs' if len(left) == 1 else 'need'} attention")
        if as_before:
            parts.append(f"{len(as_before)} {'stays as it was' if len(as_before) == 1 else 'stay as they were'}")
        print("; ".join(parts) + f".{advice}")
    return 1 if left or as_before else 0


async def _capture_without_window(chosen: List[CapturedPage], pages: AgentPages, max_pages: int,
                                  report: Callable[..., None]) -> Set[str]:
    """Returns the IDs of the pages that were captured."""
    captured = set()
    async with BatchBrowserManager(max_retries=1, max_concurrent_pages=max_pages) as browser:
        async def capture(page: CapturedPage) -> None:
            result = await capture_url(page.url, browser, logger)
            after = await asyncio.to_thread(pages.store, page, result)
            if result.ok:
                captured.add(page.id)
            if not result.ok and after.entry.stored:
                report(after, FAILED, f"{result.error}; what was captured before is kept")
            else:
                report(after, after.status, _about(after, pages))
        await asyncio.gather(*map(capture, chosen))
    return captured


async def _capture_in_window(chosen: List[CapturedPage], pages: AgentPages, patience: float,
                             report: Callable[..., None]) -> Tuple[Set[str], int]:
    """Returns the IDs of the pages that were captured, and how many pages waited for a person until it was too long."""
    told, about = set(), {}

    async def store(job: Job, capture: Capture) -> None:
        after = await asyncio.to_thread(pages.store, job.owner, capture, confirmed=job.confirmed)
        about[job] = await asyncio.to_thread(_about, after, pages)

    def changed(job: Job) -> None:
        if job.state in (WAITING, STORED, FAILED, SKIPPED) and (job, job.state, job.message) not in told:
            told.add((job, job.state, job.message))
            report(job.owner, job.state, job.message or (about[job] if job.state == STORED else ""))

    jobs = [Job(page.url, by_hand=page.looks_right, owner=page) for page in chosen]
    window = CaptureWindow(store, logger, changed, patience=patience)
    try:
        await window.add(jobs)
        await window.finish()
    finally:
        await window.close()
    return {job.owner.id for job in jobs if job.state == STORED}, sum(job.in_vain for job in jobs)


def _store(args: argparse.Namespace, pages: AgentPages) -> int:
    page = pages.meant(args.page, _one(pages.find(args.page, args.tasks)))
    files, folder = with_folders(args.files)
    capture = asyncio.run(read_files(files, folder))
    if advice := hint(files, folder):
        print(advice, file=sys.stderr)
    return _print_pages([pages.store(page, capture, confirmed=True)], pages, args.json)


def _decide(args: argparse.Namespace, pages: AgentPages) -> int:
    """``accept``, ``flag``, or ``clear``, which :meth:`AgentPages.decide` calls the same."""
    return _print_pages(pages.decide(dict.fromkeys(_pages(args.pages, args, pages), args.action)), pages, args.json)


def _remove(args: argparse.Namespace, pages: AgentPages) -> int:
    for page, listed in [(pages.meant(reference, listed), listed) for reference in args.pages
                         for listed in pages.find(reference, args.tasks)]:  # all of them before anything is changed
        print(f"{'removed' if pages.remove(page) else 'nothing was stored':<8}  {page.id}  {page.url}")
        if page.id != listed.id:
            print(f"The capture of {listed.url} led to that page, and is used for both. To delete it: "
                  f"mind2web2 pages remove {_common.agent_with_folders(args)} {listed.id}")
    return 0


def _add(args: argparse.Namespace, pages: AgentPages) -> int:
    if len(args.tasks or []) != 1:
        raise ValueError("Name the task of the page with --task")
    return _print_pages([pages.add(args.tasks[0], args.url)], pages, args.json)


# ------------------------------------------------------------------ what they share


def _pages(references: Iterable[str], args: argparse.Namespace, pages: AgentPages) -> List[CapturedPage]:
    """The pages that the command names, all of them known before anything is changed."""
    found = {}
    for reference in references:
        for page in pages.find(reference, args.tasks):
            found[page.id] = page
            if pages.meant(reference, page).id != page.id:
                print(f"The capture of {page.url} led to {reference}, and is used for both.", file=sys.stderr)
    return list(found.values())


def _one(found: List[CapturedPage]) -> CapturedPage:
    if len(found) > 1:
        raise ValueError("Several tasks have this page; give one of the IDs: "
                         + ", ".join(f"{page.id} ({page.task_id})" for page in found))
    return found[0]


def _about(page: CapturedPage, pages: AgentPages) -> str:
    """What seems wrong with a page, or else what it calls itself."""
    if page.finding is not None:
        return page.finding.message
    return f"“{heading}”" if (heading := pages.heading(page)) else ""


def _files(page: CapturedPage, pages: AgentPages) -> List[str]:
    return [str(path) for path in pages.cache(page.task_id).files(page.entry)]


def _as_dict(page: CapturedPage, pages: AgentPages) -> dict[str, Any]:
    entry = page.entry
    return {"id": page.id, "task": page.task_id, "url": page.url, "status": page.status,
            "needs_attention": page.needs_attention, "problem": page.finding.message if page.finding else None,
            "heading": pages.heading(page) or None,
            "type": entry.type if entry.stored else None, "files": _files(page, pages), "time": entry.time or None,
            "final_url": entry.final_url or None, "cited_by": list(page.cited_by)}


def _print_pages(listed: Iterable[CapturedPage], pages: AgentPages, as_json: bool) -> int:
    if as_json:
        _print_json([_as_dict(page, pages) for page in listed])
    else:
        for page in listed:
            print(f"{page.status:<8}  {page.id}  {page.url}")
    return 0


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False))


def _count(number: int, noun: str) -> str:
    return f"{number:,} {noun}{'' if number == 1 else 's'}"
