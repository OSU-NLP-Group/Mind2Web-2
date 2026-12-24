"""``mind2web2 pages``: look at the captured pages of an agent, and fix them, from the command line.

The commands do what the app (``mind2web2 review``) does, for scripts and for
coding agents: none of them asks a question, each names pages by a short ID that
stays the same, ``--json`` prints data instead of text, and the exit status says
whether it worked.  See :mod:`mind2web2.review` for what is wrong with a page,
and ``docs/page-review.md`` for the steps.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import logging
import sys
from pathlib import Path
from typing import Any, Iterable, List, Optional

from patchright.async_api import Error as PlaywrightError
from PIL import Image

from . import _common
from ..capture_window import FAILED, LOADING, SKIPPED, STORED, WAITING, CaptureWindow, Job, WindowError
from ..config import EvaluatorConfig
from ..crawl import capture_page
from ..pages import read_page
from ..review import AgentPages, CapturedPage, PageNotFound
from ..utils.page_info_retrieval import BatchBrowserManager, BrowserNotInstalled, Capture, html_to_markdown
from ..utils.pdf import is_pdf

logger = logging.getLogger(__name__)

WORKFLOW = """\
to fix the pages of an agent:
  mind2web2 pages list my_agent                       the pages that need attention, with their IDs
  mind2web2 pages capture my_agent                    try all of them again
  mind2web2 pages capture my_agent --window           the rest in a browser window, where a person can pass checks
  mind2web2 pages show my_agent 1a2b3c4d              what was captured, and which passages cite the page
  mind2web2 pages accept my_agent 1a2b3c4d            keep a page as it is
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
    command.add_argument("--all", action="store_true", help="List every page.")

    command = add("show", _show, "Show what was captured of a page, and the passages of the answers that cite it.", "")
    command.add_argument("--text", action="store_true", help="Print the whole text of the page, not only its beginning.")
    command.add_argument("--images", type=Path, metavar="DIR",
                         help="Write the pictures of the page to this directory, in parts that a model can read, as the "
                              "judge gets them.")

    command = add("capture", _capture, "Capture pages again: the given ones, or all that need attention.", "*")
    command.add_argument("--window", action="store_true",
                         help="Use a visible window of Google Chrome, where a person can pass a check or log in. Pages "
                              "that need nobody are captured by themselves.")
    command.add_argument("--wait", type=_common.positive_seconds, default=300.0, metavar="SECONDS",
                         help="How long a page may wait for a person in the window (default: %(default)s).")
    command.add_argument("--max-pages", type=_common.positive_int, default=5,
                         help="Pages open at once without --window (default: %(default)s).")

    command = add("store", _store, "Store files as the content of a page.", "")
    command.add_argument("files", nargs="+", type=Path, metavar="file",
                         help="A PDF; a page saved as .mhtml or .html, which is then rendered; or the text (.md, .txt, "
                              "or .html) with one or more pictures of the page from top to bottom (.png, .jpg).")

    add("accept", _accept, "Keep pages as they are, although something seems wrong with them.", "+")
    add("flag", _flag, "Mark pages as wrong, so that they are captured again; they are used until then.", "+")
    add("clear", _clear, "Take back 'accept' or 'flag'.", "+")
    add("remove", _remove, "Delete what is stored for pages.", "+", json_output=False)
    command = add("add", _add, "List a page that is cited in a form that was not found, to capture it.")
    command.add_argument("url", help="URL of the page; --task names the task.")
    command = add("rename", _rename, "Give a page another URL, under which the evaluation then finds it.", "")
    command.add_argument("url", help="The new URL.")


def run(args: argparse.Namespace) -> int:
    pages = AgentPages(args.agent, args.cache_dir, args.answers_dir)
    if not (pages.cache_dir.is_dir() or pages.answers_dir.is_dir()):
        known = sorted({d.name for root in (args.cache_dir, args.answers_dir) if root.is_dir()
                        for d in root.iterdir() if d.is_dir() and not d.name.startswith(".") and d.name != "logs"})
        print(f"No agent {args.agent!r} under {args.answers_dir} or {args.cache_dir}. "
              f"Agents: {', '.join(known) or 'none'}", file=sys.stderr)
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
    if args.json:
        _print_json([_as_dict(page, pages) for page in shown])
        return 0
    attention = sum(page.needs_attention for page in everything)
    print(f"{args.agent}: {_count(len(everything), 'page')} in {_count(len(tasks), 'task')}, "
          f"{attention or 'none'} of them {'needs' if attention == 1 else 'need'} attention")
    for task_id, listed in tasks.items():
        rows = [page for page in listed if page in shown]
        if rows:
            print(f"\n{task_id}")
            for page in rows:
                print(f"  {page.id}  {page.status:<8}  {page.url}" + (f"\n{'':22}{page.finding.message}"
                                                                      if page.finding else ""))
    if attention:
        print(f"\nTo capture them again: mind2web2 pages capture {args.agent}")
    return 0


def _show(args: argparse.Namespace, pages: AgentPages) -> int:
    page = _one(pages.find(args.page, args.tasks))
    entry, cited = page.entry, pages.passages(page)
    view = (read_page(pages.cache(page.task_id), page.url, entry, EvaluatorConfig(), logger) if entry.stored else None)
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
                     "text": view.text if view is not None else None})
        return 0
    facts = {"Page": page.id, "Task": page.task_id, "URL": page.url, "Led to": entry.final_url,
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
        text = view.text.strip()
        part = text if args.text or len(text) <= 1500 else text[:1500]
        print(f"\nText ({len(text):,} characters" + (f", the first {len(part):,}; --text prints all" if part != text
                                                     else "") + f"):\n{part}")
    return 0


def _capture(args: argparse.Namespace, pages: AgentPages) -> int:
    chosen = (_pages(args, pages) if args.pages else
              [page for task_id in args.tasks or pages.task_ids() for page in pages.pages(task_id) if page.needs_attention])
    if not chosen:
        print("[]" if args.json else "No page needs attention.")
        return 0

    def report(page: CapturedPage, word: str, message: str = "") -> None:
        if not args.json:
            print(f"{word:<8}  {page.id}  {page.url}" + (f"  ({message})" if message else ""), flush=True)

    after = asyncio.run(_capture_in_window(chosen, pages, args.wait, report) if args.window
                        else _capture_without_window(chosen, pages, args.max_pages, report))
    left = [page for page in after if page.needs_attention]
    if args.json:
        _print_json([_as_dict(page, pages) for page in after])
    elif left:
        print(f"{len(left)} of {_count(len(after), 'page')} still {'needs' if len(left) == 1 else 'need'} attention. "
              + (f"Each waited {args.wait:.0f} seconds for a person; --wait changes that." if args.window else
                 "To capture them where a person can help: add --window"))
    else:
        print(f"Captured {_count(len(after), 'page')}; none needs attention any more.")
    return 1 if left else 0


async def _capture_without_window(chosen: List[CapturedPage], pages: AgentPages, max_pages: int, report
                                  ) -> List[CapturedPage]:
    async with BatchBrowserManager(max_retries=1, max_concurrent_pages=max_pages) as browser:
        async def capture(page: CapturedPage) -> CapturedPage:
            await capture_page([page.url], pages.cache(page.task_id), browser, logger)
            [after] = pages.find(page.url, [page.task_id])
            report(after, after.status, after.finding.message if after.finding else "")
            return after
        return await asyncio.gather(*map(capture, chosen))


async def _capture_in_window(chosen: List[CapturedPage], pages: AgentPages, patience: float, report
                             ) -> List[CapturedPage]:
    by_job = {}

    async def store(job: Job, capture: Capture) -> None:
        await asyncio.to_thread(pages.store, by_job[job], capture)

    def changed(job: Job) -> None:
        if job.state in (WAITING, STORED, FAILED, SKIPPED):
            report(by_job[job], job.state, job.message)

    for page in chosen:  # a page with which nothing seems wrong has to be put right by the person first
        by_job[Job(page.task_id, page.url, by_hand=page.status in ("ready", "accepted", "flagged", "missing"))] = page
    window = CaptureWindow(store, logger, changed, patience=patience)
    try:
        await window.add(by_job)
        await window.finish()
    finally:
        await window.close()
    return [pages.find(page.url, [page.task_id])[0] for page in chosen]


def _store(args: argparse.Namespace, pages: AgentPages) -> int:
    page = _one(pages.find(args.page, args.tasks))
    capture = asyncio.run(_read_files(args.files))
    return _print_pages([pages.store(page, capture, confirmed=True)], pages, args.json)


async def _read_files(files: List[Path]) -> Capture:
    """The capture that files from another browser hold."""
    kinds = {file: file.suffix.lower() for file in files}
    pictures = [file for file in files if kinds[file] in (".png", ".jpg", ".jpeg", ".webp")]
    others = [file for file in files if file not in pictures]
    if len(others) != 1:
        raise ValueError("Give one PDF, one saved page (.mhtml or .html), or one text file with pictures of the page")
    [file] = others
    data = file.read_bytes()
    if is_pdf(data):
        return Capture(pdf=data)
    if pictures:
        text = data.decode("utf-8", errors="replace")
        return Capture(text=html_to_markdown(text) if kinds[file] in (".html", ".htm") else text,
                       screenshot=[picture.read_bytes() for picture in pictures])
    if kinds[file] not in (".mhtml", ".mht", ".html", ".htm"):
        raise ValueError(f"{file} is neither a PDF nor a saved page (.mhtml or .html); a text needs pictures of the page")
    async with BatchBrowserManager(max_retries=1) as browser:
        capture = await browser.capture(file.resolve().as_uri(), logger)
    if not capture.ok:
        raise ValueError(f"{file} shows no page: {capture.error}")
    capture.final_url = None
    return capture


def _accept(args: argparse.Namespace, pages: AgentPages) -> int:
    return _print_pages([pages.accept(page) for page in _pages(args, pages)], pages, args.json)


def _flag(args: argparse.Namespace, pages: AgentPages) -> int:
    return _print_pages([pages.flag(page) for page in _pages(args, pages)], pages, args.json)


def _clear(args: argparse.Namespace, pages: AgentPages) -> int:
    return _print_pages([pages.clear(page) for page in _pages(args, pages)], pages, args.json)


def _remove(args: argparse.Namespace, pages: AgentPages) -> int:
    for page in _pages(args, pages):
        print(f"{'removed' if pages.remove(page) else 'nothing was stored':<8}  {page.id}  {page.url}")
    return 0


def _add(args: argparse.Namespace, pages: AgentPages) -> int:
    if len(args.tasks or []) != 1:
        raise ValueError("Name the task of the page with --task")
    return _print_pages([pages.add(args.tasks[0], args.url)], pages, args.json)


def _rename(args: argparse.Namespace, pages: AgentPages) -> int:
    return _print_pages([pages.rename(_one(pages.find(args.page, args.tasks)), args.url)], pages, args.json)


# ------------------------------------------------------------------ what they share


def _pages(args: argparse.Namespace, pages: AgentPages) -> List[CapturedPage]:
    """The pages that the command names, all of them known before anything is changed."""
    return list({page.id: page for reference in args.pages for page in pages.find(reference, args.tasks)}.values())


def _one(found: List[CapturedPage]) -> CapturedPage:
    if len(found) > 1:
        raise ValueError("Several tasks have this page; give one of the IDs: "
                         + ", ".join(f"{page.id} ({page.task_id})" for page in found))
    return found[0]


def _files(page: CapturedPage, pages: AgentPages) -> List[str]:
    return [str(path) for path in pages.cache(page.task_id).files(page.entry)]


def _as_dict(page: CapturedPage, pages: AgentPages) -> dict[str, Any]:
    entry = page.entry
    return {"id": page.id, "task": page.task_id, "url": page.url, "status": page.status,
            "needs_attention": page.needs_attention, "problem": page.finding.message if page.finding else None,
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
