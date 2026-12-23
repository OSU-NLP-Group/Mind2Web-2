"""The Cache Manager's web server: its API, its page, and who may use them."""
from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Iterable, Optional

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers, MutableHeaders

from .routes import router
from .session import Folder, Session

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
ANY_ADDRESS = "*"


def create_app(cache_folder: Optional[Path] = None, answers_dir: Optional[Path] = None,
               allowed_hosts: Iterable[str] = LOOPBACK_HOSTS) -> FastAPI:
    """The server's app, with ``cache_folder`` loaded; see :class:`LocalRequestGuard` for ``allowed_hosts``."""
    app = FastAPI(title="Cache Manager")
    app.state.session = Session(answers_dir)
    if cache_folder is not None:
        app.state.session.folder = Folder(cache_folder)
    app.include_router(router)
    app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")
    app.add_api_route("/", lambda: FileResponse(FRONTEND_DIR / "index.html"), include_in_schema=False)
    app.add_middleware(LocalRequestGuard, allowed_hosts=allowed_hosts)
    return app


class LocalRequestGuard:
    """ASGI middleware that keeps other web pages out.

    The API has no authentication, and every page open in the reviewer's
    browser, including the pages being captured, can send requests to it.

    - The ``Host`` header must name one of ``allowed_hosts``, or any IP address if
      :data:`ANY_ADDRESS` is among them.  A page that points its own domain at
      this machine (DNS rebinding) sends that domain and is refused.
    - A request that can change something and has an ``Origin``, as browsers
      send with it, must come from this server's own page or from an extension.
    - No other site may show the Cache Manager in a frame, to make the reviewer
      click its buttons unknowingly.

    No CORS headers are sent, so other pages cannot read responses either.
    """

    def __init__(self, app, allowed_hosts: Iterable[str]):
        self.app = app
        self.allowed_hosts = frozenset(host.lower() for host in allowed_hosts)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_unframed(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Content-Security-Policy"] = "frame-ancestors 'self'"
                headers["X-Frame-Options"] = "SAMEORIGIN"
            await send(message)

        reason = self.refusal(scope)
        app = JSONResponse({"detail": reason}, status_code=403) if reason else self.app
        await app(scope, receive, send_unframed)

    def refusal(self, scope) -> Optional[str]:
        """Why a request is refused, or ``None``."""
        headers = Headers(scope=scope)
        host = headers.get("host", "").lower()
        name = host.rpartition("]")[0].lstrip("[") if host.startswith("[") else host.partition(":")[0]
        if name not in self.allowed_hosts and not (ANY_ADDRESS in self.allowed_hosts and _is_address(name)):
            return f"This server does not answer for the host {host!r} (see run.py --host)"
        origin = headers.get("origin")
        if (scope["method"] not in ("GET", "HEAD", "OPTIONS") and origin is not None
                and origin.lower() != f"{scope['scheme']}://{host}" and not origin.startswith("chrome-extension://")):
            return f"Requests from {origin} are not accepted"
        return None


def _is_address(name: str) -> bool:
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False
