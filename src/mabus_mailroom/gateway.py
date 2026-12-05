"""The door half of the Google gateway split: `serve --http-writes --google-auth-socket ...`.

In gateway mode the MCP server holds NO Google credential of any kind: no token store is
opened, there is no OAuth cache, and the only way out is the google-auth adapter's Unix socket.
Each per-account client (the unchanged :class:`~mabus_mailroom.gmail.GmailClient`,
CalendarClient and DriveClient) keeps building the same absolute Google URLs; the transport
below rewrites them onto the adapter leg, carrying just the account alias, the body and its
content-type. The ``Authorization`` header the clients attach is a placeholder and is dropped
here — and again on the adapter leg, which builds its own.

The frontend validates the Google host against the path family before anything is sent, so a
future client call aimed at some other host fails inside this process rather than at the
adapter.

The write port itself answers one local user only (``--http-peer-user``, the gateway's): every
HTTP request's peer socket is looked up in ``/proc/self/net/tcp`` by its 4-tuple and its owner
uid must match. A firewall rule in front of the port is a second limit, never the only one: a
flushed rule set must not open the write tools to every local user (security review S1).
"""

from __future__ import annotations

import asyncio
import logging
import pwd
import socket
import sys
from typing import Any, Awaitable, Callable

import httpx

from .config import Config
from .service import MultiGmail
from .gmail import GmailClient
from .calendar import CalendarClient
from .drive import DriveClient
from . import googlewire as gw

ADAPTER_BASE_URL = "http://mabus-google-auth.internal"   # the adapter ignores Host entirely
FRONTEND_TIMEOUT = httpx.Timeout(120.0, connect=10.0)

PLACEHOLDER_TOKEN = "not-held-here"

log = logging.getLogger("mabus_mailroom")


async def _no_token(force: bool) -> str:
    """The door's token getter: there is nothing to hand out. The adapter holds the tokens."""
    return PLACEHOLDER_TOKEN


class GatewayMisdirect(httpx.TransportError):
    """A client tried to leave through the adapter with a URL the fixed families do not cover."""


class GoogleAuthTransport(httpx.AsyncBaseTransport):
    """One account's way out: Google URLs in, adapter requests out, responses back.

    ``inner`` is the AF_UNIX transport for the adapter socket (an ``httpx.MockTransport`` in
    tests). Every request is rebuilt from scratch — method, validated target, content-type,
    ``x-mailroom-alias`` — so nothing else the caller set (its placeholder Authorization
    included) can reach the adapter.
    """

    def __init__(self, alias: str, inner: httpx.AsyncBaseTransport):
        self._alias = alias
        self._inner = inner
        self._client = httpx.AsyncClient(transport=inner, base_url=ADAPTER_BASE_URL,
                                         timeout=FRONTEND_TIMEOUT, follow_redirects=False)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        method = request.method
        if request.url.scheme != "https" or request.url.port not in (None, 443) or request.url.userinfo:
            raise GatewayMisdirect("expected HTTPS on the default Google port without userinfo")
        try:
            target = request.url.raw_path.decode("ascii", "strict")
        except UnicodeDecodeError:
            raise GatewayMisdirect("request target is not ASCII") from None
        try:
            gw.check_host_call(request.url.host, method, target)
        except gw.TargetRefused:
            raise GatewayMisdirect("request is outside the fixed Google destinations") from None
        body = await gw.request_body(request)
        headers = {gw.ALIAS_HEADER: self._alias}
        content_type = request.headers.get("content-type")
        if body and content_type:
            headers["content-type"] = content_type
        resp = await self._client.request(method, target, content=body if body else None, headers=headers)
        out = {"content-type": resp.headers.get("content-type", "application/json")}
        return httpx.Response(resp.status_code, headers=out, content=resp.content)

    async def aclose(self) -> None:
        await self._client.aclose()


def build_gateway_service(config: Config, inner: httpx.AsyncBaseTransport,
                          read_only: bool = False) -> tuple[MultiGmail, Callable[[], Awaitable[None]]]:
    """The gateway-mode service: every configured account, no store, no OAuth state.

    Returns the service and a closer for the transports it owns. Calendars and Drive clients
    exist only for accounts whose config granted those scopes, exactly like ``build_service``.
    """
    clients: dict[str, GmailClient] = {}
    calendars: dict[str, CalendarClient] = {}
    drives: dict[str, DriveClient] = {}
    transports: list[GoogleAuthTransport] = []
    for alias, acc in config.accounts.items():
        transport = GoogleAuthTransport(alias, inner)
        transports.append(transport)
        http = httpx.AsyncClient(transport=transport, timeout=FRONTEND_TIMEOUT)
        clients[alias] = GmailClient(http, _no_token)
        if acc.can_calendar:
            calendars[alias] = CalendarClient(http, _no_token)
        if acc.can_drive:
            drives[alias] = DriveClient(http, _no_token)

    async def close() -> None:
        await asyncio.gather(*(t.aclose() for t in transports), return_exceptions=True)
        await inner.aclose()

    return MultiGmail(config, clients, read_only=read_only, calendars=calendars, drives=drives), close


# ----------------------------------------------------------------------------- caller identity (review S1)

PEER_TABLE = "/proc/self/net/tcp"
PEER_HOST = "127.0.0.1"


class PeerUserError(ValueError):
    """--http-peer-user names no usable local user."""


def resolve_peer_uid(user: str) -> int:
    """The one uid the write port answers, resolved once at start. Root is never accepted."""
    try:
        uid = int(user) if user.isdigit() else pwd.getpwnam(user).pw_uid
    except KeyError:
        raise PeerUserError(f"--http-peer-user {user!r} is neither a number nor a known user") from None
    if uid == 0:
        raise PeerUserError("--http-peer-user must not be root")
    return uid


def _proc_addr(host: str, port: int) -> str:
    packed = socket.inet_aton(host)
    return f"{int.from_bytes(packed, sys.byteorder):08X}:{port:04X}"


def peer_uid(client: tuple | None, server: tuple | None, table: str = PEER_TABLE) -> int | None:
    """The owner of the ESTABLISHED socket bound to `client` and connected to `server` (the caller's
    own socket), from the kernel's table. None when it cannot be told: refused by the caller."""
    try:
        want_local, want_rem = _proc_addr(client[0], int(client[1])), _proc_addr(server[0], int(server[1]))
    except (TypeError, ValueError, IndexError, OSError):
        return None
    found = None
    try:
        with open(table) as f:
            next(f, None)
            for line in f:
                c = line.split()
                if len(c) > 7 and c[1] == want_local and c[2] == want_rem and c[3] == "01":
                    if found is not None:
                        return None   # two rows for one 4-tuple: not a usable answer
                    found = int(c[7])
    except (OSError, ValueError):
        return None
    return found


class PeerUidGuard:
    """ASGI wrapper: an HTTP request whose peer socket is not owned by `allowed_uid` gets 403 and never
    reaches the MCP app. Lifespan passes through; any other scope type (websocket) is refused."""

    def __init__(self, app: Any, allowed_uid: int, table: str = PEER_TABLE):
        self.app = app
        self.allowed_uid = allowed_uid
        self.table = table

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] == "http":
            uid = peer_uid(scope.get("client"), scope.get("server"), self.table)
            if uid is not None and uid == self.allowed_uid:
                await self.app(scope, receive, send)
                return
            log.warning("refused a caller on the write port (peer uid %s)", uid)
            body = b'{"error": "this port answers one local user only"}'
            await send({"type": "http.response.start", "status": 403,
                        "headers": [(b"content-type", b"application/json"),
                                    (b"content-length", str(len(body)).encode())]})
            await send({"type": "http.response.body", "body": body})
            return
        raise RuntimeError("only HTTP is served on the write port")


async def run_guarded_http(server: Any, host: str, port: int, allowed_uid: int) -> None:
    """MCPServer.run_streamable_http_async with the peer check in front of the app (IPv4 loopback only:
    the 4-tuple lookup reads the IPv4 table)."""
    import uvicorn

    if host != PEER_HOST:
        raise PeerUserError("the write port with --http-peer-user listens on 127.0.0.1 only")
    app = PeerUidGuard(server.streamable_http_app(host=host), allowed_uid)
    config = uvicorn.Config(app, host=host, port=port, log_level=server.settings.log_level.lower())
    await uvicorn.Server(config).serve()
