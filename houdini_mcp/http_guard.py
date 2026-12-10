"""Host/Origin guard for the HTTP MCP endpoint (DNS-rebinding protection).

Pure ASGI middleware; depends only on starlette and the standard library.
"""

import logging
import os
from urllib.parse import urlsplit

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger("houdini_mcp.http_guard")

_LOOPBACK = ("localhost", "127.0.0.1", "::1")
_WILDCARD_BINDS = ("0.0.0.0", "::")


def allowed_hosts_from_env(bind_host: str) -> frozenset[str]:
    """Names accepted in the Host/Origin headers.

    Always loopback; the bind address unless it is a wildcard; plus every entry
    of the comma-separated MCP_ALLOWED_HOSTS environment variable (read now).
    """
    hosts = set(_LOOPBACK)
    bind = bind_host.strip().lower()
    if bind and bind not in _WILDCARD_BINDS:
        hosts.add(bind)
    for entry in os.environ.get("MCP_ALLOWED_HOSTS", "").split(","):
        entry = entry.strip().lower()
        if entry:
            hosts.add(entry)
    return frozenset(hosts)


def _host_without_port(value: str) -> str:
    value = value.strip().lower()
    if value.startswith("["):
        end = value.find("]")
        return value[1:end] if end != -1 else value[1:]
    if value.count(":") == 1:
        return value.split(":", 1)[0]
    return value


class HostOriginGuard:
    """Refuse HTTP requests whose Host or Origin is not an allowed name."""

    def __init__(self, app: ASGIApp, allowed_hosts: frozenset[str]) -> None:
        self.app = app
        self.allowed_hosts = allowed_hosts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {k.lower(): v for k, v in scope.get("headers", [])}

        raw_host = headers.get(b"host", b"").decode("latin-1")
        host = _host_without_port(raw_host)
        if not host or host not in self.allowed_hosts:
            await self._refuse(scope, receive, send, "Host", raw_host)
            return

        raw_origin = headers.get(b"origin")
        if raw_origin is not None:
            origin = raw_origin.decode("latin-1")
            try:
                origin_host = (urlsplit(origin).hostname or "").lower()
            except ValueError:
                origin_host = ""
            if origin.strip().lower() == "null" or origin_host not in self.allowed_hosts:
                await self._refuse(scope, receive, send, "Origin", origin)
                return

        await self.app(scope, receive, send)

    async def _refuse(
        self, scope: Scope, receive: Receive, send: Send, header: str, value: str
    ) -> None:
        logger.warning("Refused request with disallowed %s header: %r", header, value)
        response = JSONResponse(
            {
                "error": "forbidden_host",
                "message": f"{header} header is not an allowed host",
            },
            status_code=403,
        )
        await response(scope, receive, send)
