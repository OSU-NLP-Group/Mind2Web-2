"""``mind2web2 cache``: store the webpages an agent's answers cite, so that evaluation reads them from disk.

For each task, the URLs in the task's ``answer_<k>.md`` files are found with a
regular expression, and every page is stored in
``<cache-dir>/<agent>/<task_id>/``; see :mod:`mind2web2.crawl`.  A page that
several answers cite is captured once, and when that fails, the other
spellings of its URL are tried.  Pages that are already cached are skipped, and
so are pages whose capture failed before, unless ``--retry-failed``.  Pages
that a person added or reset in the Cache Manager (``cache_manager_web/``) are
captured too.  Selected tasks without ``answer_<k>.md`` files are skipped.  All
tasks share one browser with at most ``--max-pages`` pages open.  A cited URL
that the crawl did not find is captured by ``mind2web2 evaluate`` when a check
needs it.

The command prints one line per task with the number of its pages and how many
of them ended in each outcome.  The Cache Manager lists the failed ones for
review.  Exits with status 1 when no selected task has answers, the task list
cannot be read, the browser cannot be started, a task's answers or cache cannot
be read, or a URL raised an unexpected error; and 0 otherwise, including when
captures failed.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from patchright.async_api import Error as PlaywrightError

from . import _common
from ..crawl import OUTCOMES, TaskCrawl, cache_answers
from ..submission import list_answer_files
from ..utils.logging_setup import close_run_logging, configure_run_logging
from ..utils.page_info_retrieval import BatchBrowserManager

INSTALL_BROWSER = "uv run patchright install --no-shell chromium"


def register(subparsers) -> None:
    parser = subparsers.add_parser(
        "cache", help="Store the webpages cited in an agent's answers.",
        description="Find the URLs in an agent's answers and store every page (text and screenshot, "
                    "or the PDF) in <cache-dir>/<agent>/<task_id>/, so that evaluation reads them from "
                    "disk. Failed captures are recorded for review in the Cache Manager.",
    )
    _common.add_agent(parser)
    _common.add_answers_dir(parser)
    _common.add_cache_dir(parser)
    _common.add_task_filter(parser, default="the tasks the agent has answers for (task directories under "
                                            "<answers-dir>/<agent>/ with answer_<k>.md files)")
    parser.add_argument("--max-pages", type=_common.positive_int, default=5,
                        help="Browser pages open at once, across all tasks (default: %(default)s).")
    parser.add_argument("--page-timeout", type=_common.positive_seconds, default=90.0,
                        help="Seconds one capture attempt may take (default: %(default)s).")
    parser.add_argument("--attempts", type=_common.positive_int, default=1,
                        help="Capture attempts per page when an attempt raises or times out (default: %(default)s).")
    parser.add_argument("--retry-failed", action="store_true",
                        help="Crawl URLs whose capture failed in an earlier crawl again.")
    parser.add_argument("--headed", action="store_true", help="Show the browser's window.")
    parser.set_defaults(run=run)


def run(args: argparse.Namespace) -> int:
    agent_dir = args.answers_dir / args.agent
    try:
        tasks = _common.selected_tasks(args, _common.answer_task_ids(agent_dir))
    except (OSError, ValueError) as exc:
        print(f"Cannot read the task list: {exc}", file=sys.stderr)
        return 1
    task_ids = [t.task_id for t in tasks if list_answer_files(agent_dir / t.task_id)]
    if not task_ids:
        print(f"No answer_<k>.md files found for the selected tasks of agent {args.agent!r} under "
              f"{args.answers_dir}.", file=sys.stderr)
        return 1

    run_log = configure_run_logging(args.cache_dir / "logs", "cache", console=False)
    try:
        print(f"Caching {len(task_ids)} tasks of {args.agent!r} into {args.cache_dir / args.agent} "
              f"(log: {run_log}.log)")
        if len(task_ids) < len(tasks):
            print(f"Skipping {len(tasks) - len(task_ids)} tasks that have no answer_<k>.md files.")
        reports = asyncio.run(_crawl(args, task_ids, logging.getLogger("mind2web2.crawl")))
    except PlaywrightError as exc:
        print(f"The browser cannot be started. If it is not installed, run: {INSTALL_BROWSER}\n\n{exc}", file=sys.stderr)
        return 1
    finally:
        close_run_logging()

    print(_format_reports(reports))
    failed = sum(r.outcomes["failed"] + r.outcomes["blocked"] for r in reports)
    if failed:
        print(f"{failed} URLs could not be captured; review them with the Cache Manager: "
              f"uv run python cache_manager_web/run.py {args.agent}")
    return 1 if any(r.error or r.outcomes["error"] for r in reports) else 0


async def _crawl(args: argparse.Namespace, task_ids, logger) -> list[TaskCrawl]:
    async with BatchBrowserManager(headless=not args.headed, max_concurrent_pages=args.max_pages,
                                   max_retries=args.attempts, page_timeout=args.page_timeout) as browser:
        return await cache_answers(args.agent, task_ids, answers_root=args.answers_dir, cache_root=args.cache_dir,
                                   browser=browser, logger=logger, retry_failed=args.retry_failed)


def _format_reports(reports: list[TaskCrawl]) -> str:
    """One line per task (URL count, outcome counts, error), then the totals."""
    width = max([len(r.task_id) for r in reports] + [5])
    header = f"{'task':<{width}}  {'urls':>5}  " + "  ".join(f"{o:>7}" for o in OUTCOMES)
    lines = [header]
    for r in reports:
        counts = "  ".join(f"{r.outcomes[o]:>7}" for o in OUTCOMES)
        lines.append(f"{r.task_id:<{width}}  {r.urls:>5}  {counts}" + (f"  {r.error}" if r.error else ""))
    total = sum(r.urls for r in reports)
    counts = "  ".join(f"{sum(r.outcomes[o] for r in reports):>7}" for o in OUTCOMES)
    lines.append(f"{'total':<{width}}  {total:>5}  {counts}")
    return "\n".join(lines)
