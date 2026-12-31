"""Options shared by several subcommands, so their names, defaults, and help stay identical."""
from __future__ import annotations

import argparse
import shlex
import sys
from pathlib import Path
from typing import Iterable

from ..review import AgentPages, agent_names
from ..submission import TaskInfo, load_task_list


def positive_int(text: str) -> int:
    """``argparse`` type for a count: an integer of at least 1."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {value}")
    return value


def port(text: str) -> int:
    """``argparse`` type for a TCP port to listen on."""
    value = positive_int(text)
    if value > 65535:
        raise argparse.ArgumentTypeError(f"must be at most 65535, got {value}")
    return value


def positive_seconds(text: str) -> float:
    """``argparse`` type for a duration: a finite number of seconds greater than 0."""
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if not 0 < value < float("inf"):
        raise argparse.ArgumentTypeError(f"must be a number of seconds greater than 0, got {text}")
    return value


def add_agent(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("agent", help="Agent name: the agent's directory name under the answers, cache, and results directories.")


def agent_exists(args: argparse.Namespace) -> bool:
    """Whether the agent has answers or a cache; if not, prints which agents there are."""
    known = agent_names(args.cache_dir, args.answers_dir)
    if args.agent not in known:
        print(f"No agent {args.agent!r} under {args.answers_dir} or {args.cache_dir}. "
              f"Agents: {', '.join(known) or 'none'}", file=sys.stderr)
    return args.agent in known


def agent_with_folders(args: argparse.Namespace) -> str:
    """The agent as a command has to name it: with the folders of its answers and its cache, unless they are the usual ones."""
    return shlex.join([args.agent, *(word for option, folder, usual in (("--cache-dir", args.cache_dir, "cache"),
                                                                        ("--answers-dir", args.answers_dir, "answers"))
                                     if str(folder) != usual for word in (option, str(folder)))])


def advice_on_pages(args: argparse.Namespace, task_ids: Iterable[str]) -> str:
    """How to fix the cited pages of these tasks that need attention, or "" if there are none.

    Pages that nobody has tried to capture yet do not count, since the evaluation captures them.
    """
    agent_pages, cited = AgentPages(args.agent, args.cache_dir, args.answers_dir), []
    for task_id in task_ids:
        try:
            cited += [page for page in agent_pages.pages(task_id) if page.cited_by]
        except ValueError:  # its cache cannot be read, which the command itself reports
            continue
    broken = sum(page.needs_attention and page.status != "pending" for page in cited)
    if not broken:
        return ""
    agent = agent_with_folders(args)
    return (f"{broken} of the {len(cited)} cited pages {'needs' if broken == 1 else 'need'} attention, for example because "
            f"a site refused the browser or asked for a login.\nA claim that needs such a page usually fails, whether it is "
            f"right or not. To capture the pages in a window of Chrome, where you can help:\n"
            f"  uv run mind2web2 review {agent}                    # in an app\n"
            f"  uv run mind2web2 pages capture {agent} --window    # from the command line")


def add_answers_dir(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--answers-dir", type=Path, default=Path("answers"),
                        help="Directory holding <agent>/<task_id>/answer_<k>.md (default: %(default)s).")


def add_results_dir(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--results-dir", type=Path, default=Path("eval_results"),
                        help="Directory the evaluation writes results to (default: %(default)s).")


def add_cache_dir(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--cache-dir", type=Path, default=Path("cache"),
                        help="Directory of the page caches, one per <agent>/<task_id> (default: %(default)s).")


def _task_list_help(default: str) -> str:
    return ("Tasks of the split: a CSV with a task_id column (dev_set.csv / test_set.csv from the Hugging Face "
            "dataset), a text file with one task ID per line, or a directory of eval scripts. "
            f"Default: {default}.")


def add_task_selection(parser: argparse.ArgumentParser, default: str) -> None:
    """``--task-list`` and ``--num-runs``.

    ``default`` says which tasks the command processes without ``--task-list``.
    """
    parser.add_argument("--task-list", type=Path, default=None, help=_task_list_help(default))
    parser.add_argument("--num-runs", type=positive_int, default=None,
                        help="Runs per task (the leaderboard uses 3). Default: the highest run index found.")


def add_task_filter(parser: argparse.ArgumentParser, default: str) -> None:
    """``--task-list`` or ``--task``: which of the agent's tasks a command processes.

    ``default`` says which tasks the command processes without either option.
    """
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--task-list", type=Path, default=None, help=_task_list_help(default))
    group.add_argument("--task", dest="tasks", action="append", metavar="TASK_ID", default=None,
                       help="Process only this task; repeat the option for several tasks.")


def answer_task_ids(agent_dir: Path) -> list[str]:
    """The task directories under an agent's answers directory, sorted; empty if it does not exist."""
    if not agent_dir.is_dir():
        return []
    return sorted(p.name for p in agent_dir.iterdir() if p.is_dir() and not p.name.startswith("."))


def selected_tasks(args: argparse.Namespace, discovered: list[str]) -> list[TaskInfo]:
    """The tasks given with ``--task``, else those of ``--task-list``, else the ``discovered`` task IDs."""
    if args.tasks:
        return [TaskInfo(task_id) for task_id in dict.fromkeys(args.tasks)]
    return resolve_tasks(args.task_list, discovered)


def resolve_tasks(task_list: Path | None, discovered: list[str]) -> list[TaskInfo]:
    """The tasks named by ``--task-list``, or the discovered task IDs when it is not given.

    Raises ``OSError`` or ``ValueError`` if the task list cannot be read (see
    :func:`~mind2web2.submission.load_task_list`).
    """
    if task_list is None:
        return [TaskInfo(task_id) for task_id in discovered]
    return load_task_list(task_list)
