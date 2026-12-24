"""Who may use the app: its own page, and nobody else."""
from __future__ import annotations

import ipaddress
from typing import Iterable, Optional

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse

LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
ANY_ADDRESS = "*"

# The page needs nothing but its own files, so whatever a captured page or an answer might bring in is not run or loaded
_POLICY = "default-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"


class LocalRequestGuard:
    """ASGI middleware that keeps other web pages out.

    The API has no authentication, and every page open in the person's browser
    can send requests to it.

    - The ``Host`` header must name one of ``allowed_hosts``, or any IP address if
      :data:`ANY_ADDRESS` is among them.  A page that points its own domain at
      this machine (DNS rebinding) sends that domain and is refused.
    - A request that can change something and has an ``Origin``, as browsers
      send with it, must come from this server's own page.
    - No other site may show the app in a frame, to make the person click its
      buttons unknowingly.

    No CORS headers are sent, so other pages cannot read responses either.
    """

    def __init__(self, app, allowed_hosts: Iterable[str]):
        self.app = app
        self.allowed_hosts = frozenset(host.lower() for host in allowed_hosts)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_guarded(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Content-Security-Policy"] = _POLICY
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "no-referrer"
            await send(message)

        reason = self.refusal(scope)
        app = JSONResponse({"detail": reason}, status_code=403) if reason else self.app
        await app(scope, receive, send_guarded)

    def refusal(self, scope) -> Optional[str]:
        """Why a request is refused, or ``None``."""
        headers = Headers(scope=scope)
        host = headers.get("host", "").lower()
        name = host.rpartition("]")[0].lstrip("[") if host.startswith("[") else host.partition(":")[0]
        if name not in self.allowed_hosts and not (ANY_ADDRESS in self.allowed_hosts and _is_address(name)):
            return f"This server does not answer for the host {host!r}; see the option --host"
        origin = headers.get("origin")
        if (scope["method"] not in ("GET", "HEAD", "OPTIONS") and origin is not None
                and origin.lower() != f"{scope['scheme']}://{host}"):
            return f"Requests from {origin} are not accepted"
        return None


def _is_address(name: str) -> bool:
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False
