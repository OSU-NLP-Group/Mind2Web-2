#!/usr/bin/env python3
"""Start the Cache Manager and open it in the browser.

    uv run python cache_manager_web/run.py my_agent                 # cache/my_agent
    uv run python cache_manager_web/run.py /path/to/cache/my_agent
"""
import argparse
import sys
import threading
import webbrowser
from pathlib import Path

import uvicorn

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from cache_manager_web.backend.app import ANY_ADDRESS, LOOPBACK_HOSTS, create_app  # noqa: E402

WILDCARD_HOSTS = ("0.0.0.0", "::")


def find_folder(agent: str, cache_dir: Path) -> Path:
    """The cache folder that ``agent`` names: a path, or an agent under ``cache_dir``."""
    for folder in (cache_dir / agent, Path(agent)):
        if folder.is_dir():
            return folder.resolve()
    agents = sorted(d.name for d in cache_dir.iterdir() if d.is_dir()) if cache_dir.is_dir() else []
    raise SystemExit(f"No cache folder {agent!r}; agents in {cache_dir}: {', '.join(agents) or 'none'}")


class Server(uvicorn.Server):
    async def shutdown(self, sockets=None) -> None:
        """Stop the server, which waits for every response to end, so also for the events that open pages listen to."""
        self.config.app.state.session.end_events()
        await super().shutdown(sockets)


def main() -> None:
    parser = argparse.ArgumentParser(description="Review the cached pages of an agent and capture the broken ones again.")
    parser.add_argument("agent", nargs="?", help="Agent name, looked up in --cache-dir, or the path of its cache folder.")
    parser.add_argument("--cache-dir", type=Path, default=PROJECT_ROOT / "cache",
                        help="Directory with a cache folder per agent (default: %(default)s).")
    parser.add_argument("--answers-dir", type=Path,
                        help="Directory with an answers folder per agent (default: 'answers' next to the cache directory).")
    parser.add_argument("--port", type=int, default=8000, help="Port (default: %(default)s).")
    parser.add_argument("--host", default="127.0.0.1",
                        help="Address to listen on (default: %(default)s). With 0.0.0.0, anyone who can reach this "
                             "machine can read and change the cache.")
    parser.add_argument("--no-browser", action="store_true", help="Do not open the browser.")
    args = parser.parse_args()

    folder = find_folder(args.agent, args.cache_dir) if args.agent else None
    wildcard = args.host in WILDCARD_HOSTS
    app = create_app(folder, args.answers_dir, allowed_hosts=[*LOOPBACK_HOSTS, ANY_ADDRESS if wildcard else args.host])
    if not args.no_browser:
        host = "127.0.0.1" if wildcard else f"[{args.host}]" if ":" in args.host else args.host
        opening = threading.Timer(1, webbrowser.open, [f"http://{host}:{args.port}"])
        opening.daemon = True
        opening.start()
    try:
        Server(uvicorn.Config(app, host=args.host, port=args.port)).run()
    except KeyboardInterrupt:  # Ctrl+C, which uvicorn passes on once the server has stopped
        pass


if __name__ == "__main__":
    main()
