"""``mind2web2 review``: check the captured pages of an agent in an app in the browser."""
from __future__ import annotations

import argparse
import sys

from . import _common
from ..review import agent_names


def register(subparsers) -> None:
    parser = subparsers.add_parser(
        "review", help="Check the captured pages in an app, and capture the ones that failed.",
        description="Open an app in the browser that shows the pages an agent's answers cite as they were captured, "
                    "those with a problem first, and that captures them again in a window of Google Chrome, where you "
                    "can pass checks and log in. 'mind2web2 pages' does the same from the command line.")
    parser.add_argument("agent", nargs="?", default="",
                        help="Agent whose pages to show first; the app can switch to any other. Default: the first one.")
    _common.add_cache_dir(parser)
    _common.add_answers_dir(parser)
    parser.add_argument("--port", type=_common.port, default=None,
                        help="Port of the app (default: 8642, or another one if that is in use).")
    parser.add_argument("--host", default="127.0.0.1",
                        help="Address to listen on (default: %(default)s). With 0.0.0.0, anyone who can reach this "
                             "computer can read and change the cache.")
    parser.add_argument("--no-browser", action="store_true", help="Do not open the browser.")
    parser.set_defaults(run=run, defaults={
        name: parser.get_default(name) for name in ("cache_dir", "answers_dir", "host")})


def run(args: argparse.Namespace) -> int:
    from ..review_app.server import serve  # the web framework takes a while to import, and no other command needs it

    if args.agent and not _common.agent_exists(args):
        return 1
    if not agent_names(args.cache_dir, args.answers_dir):
        print(f"No agent has answers in {args.answers_dir} or a cache in {args.cache_dir}. "
              f"Run the command in the folder that holds them, or name them with --answers-dir and --cache-dir.",
              file=sys.stderr)
        return 1
    command = ["uv", "run", "mind2web2", "review", *([args.agent] if args.agent else [])]
    for option in ("cache_dir", "answers_dir", "host"):
        if (value := getattr(args, option)) != args.defaults[option]:
            command += [f"--{option.replace('_', '-')}", str(value)]
    try:
        serve(args.cache_dir, args.answers_dir, args.agent, args.host, args.port, open_browser=not args.no_browser,
              command=command)
    except OSError as exc:
        where = args.host + (f", port {args.port}" if args.port else "")
        print(f"The app cannot listen on {where}: {exc.strerror or exc}", file=sys.stderr)
        return 1
    return 0
