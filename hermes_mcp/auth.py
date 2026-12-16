"""Bearer-token authentication with failed-attempt rate limiting, as raw ASGI middleware.

It wraps the whole app, so nothing (including the MCP transport) runs before the token is checked.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import logging
import time
from collections import deque
from typing import Callable, Iterable

from starlette.types import ASGIApp, Receive, Scope, Send

log = logging.getLogger("hermes_mcp.auth")


class FailureLimiter:
    """Per-client and global sliding-window limits on FAILED auth attempts."""

    def __init__(
        self,
        per_client: int = 5,
        global_limit: int = 30,
        window: float = 300.0,
        lockout: float = 900.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.per_client = per_client
        self.global_limit = global_limit
        self.window = window
        self.lockout = lockout
        self.clock = clock
        self._fails: dict[str, deque[float]] = {}
        self._global: deque[float] = deque()
        self._locked_until: dict[str, float] = {}
        self._global_locked_until = 0.0

    def _prune(self, q: deque[float], now: float) -> None:
        while q and now - q[0] > self.window:
            q.popleft()

    def blocked_for(self, client: str) -> float:
        """Seconds until `client` may try again (0 if not blocked)."""
        now = self.clock()
        wait = max(self._locked_until.get(client, 0.0), self._global_locked_until) - now
        return max(0.0, wait)

    def record_failure(self, client: str) -> None:
        now = self.clock()
        q = self._fails.setdefault(client, deque())
        q.append(now)
        self._prune(q, now)
        self._global.append(now)
        self._prune(self._global, now)
        if len(q) >= self.per_client:
            self._locked_until[client] = now + self.lockout
            q.clear()
        if len(self._global) >= self.global_limit:
            self._global_locked_until = now + self.lockout
            self._global.clear()
        # Bound memory: forget idle clients.
        if len(self._fails) > 1000:
            for key in [k for k, v in self._fails.items() if not v]:
                self._fails.pop(key, None)
        for key in [k for k, t in self._locked_until.items() if t <= now]:
            self._locked_until.pop(key, None)

    def record_success(self, client: str) -> None:
        self._fails.pop(client, None)


class BearerAuthMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        token: str,
        limiter: FailureLimiter | None = None,
        allowed_clients: Iterable[ipaddress.IPv4Network | ipaddress.IPv6Network] = (),
    ):
        if not token:
            raise ValueError("token required")
        self.app = app
        self._expected = f"Bearer {token}".encode("ascii")
        self.limiter = limiter or FailureLimiter()
        self.allowed_clients = tuple(allowed_clients)

    def _client_allowed(self, client: str) -> bool:
        if not self.allowed_clients:
            return True
        try:
            addr = ipaddress.ip_address(client)
        except ValueError:
            return False
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        return any(addr in net for net in self.allowed_clients)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] not in ("http", "websocket"):
            return
        client = (scope.get("client") or ("unknown", 0))[0]

        # Checked before the limiter and the token, so a peer outside the allowlist can neither
        # guess tokens nor push the global failure count up and lock the real agent out.
        if not self._client_allowed(client):
            log.warning("rejected peer %s (not in ALLOWED_CLIENTS)", client)
            await _reply(scope, send, 403, "forbidden", {})
            return

        wait = self.limiter.blocked_for(client)
        if wait > 0:
            await _reply(scope, send, 429, "too many failed attempts", {"retry-after": str(int(wait) + 1)})
            return

        provided = b""
        for name, value in scope.get("headers", []):
            if name == b"authorization":
                provided = value
                break
        # compare_digest is constant-time for equal-length inputs and does not leak the
        # expected value's contents for unequal lengths.
        if not hmac.compare_digest(provided, self._expected):
            self.limiter.record_failure(client)
            log.warning("auth failure from %s (%s)", client, "missing header" if not provided else "bad token")
            await _reply(scope, send, 401, "unauthorized", {"www-authenticate": 'Bearer realm="hermes-mcp"'})
            return

        self.limiter.record_success(client)
        await self.app(scope, receive, send)


async def _reply(scope: Scope, send: Send, status: int, message: str, extra: dict[str, str]) -> None:
    if scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": 1008})
        return
    body = json.dumps({"error": message}).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    headers += [(k.encode(), v.encode()) for k, v in extra.items()]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})
