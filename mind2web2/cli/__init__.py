"""The ``mind2web2`` command, the entry point for running the benchmark on an agent's answers.

Each subcommand lives in its own module, which defines ``register(subparsers)``
to add its parser and a ``run(args) -> int`` handler that returns the exit
status.  Paths default to directories under the current working directory
(``answers/``, ``cache/``, ``eval_scripts/``, ``eval_results/``), matching the
repository layout.

Usage::

    uv run mind2web2 validate <agent_name> --task-list test_set.csv
    uv run mind2web2 cache <agent_name>
    uv run mind2web2 review <agent_name>
    uv run mind2web2 pages list <agent_name>
    uv run mind2web2 evaluate <agent_name>
    uv run mind2web2 metrics <agent_name>
    uv run mind2web2 report <agent_name>
"""
from __future__ import annotations

import argparse
import io
import sys

from . import cache, evaluate, metrics, pages, report, review, validate

COMMANDS = (validate, cache, review, pages, evaluate, metrics, report)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mind2web2",
        description="Mind2Web 2: check a submission, cache the pages its answers cite, evaluate the "
                    "answers, compute the leaderboard metrics, and browse the results.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True, metavar="<command>")
    for command in COMMANDS:
        command.register(subparsers)
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):  # not one that a caller has put in its place
            # Pages and answers contain any character.  For a file or a pipe, Windows would choose an encoding that lacks
            # most of them, and no encoding has the halves of characters that some PDFs yield
            stream.reconfigure(encoding=None if stream.isatty() else "utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    try:
        return args.run(args)
    except KeyboardInterrupt:  # Ctrl+C
        print("\nInterrupted. What is finished is kept: run the command again to go on.", file=sys.stderr)
        return 130
