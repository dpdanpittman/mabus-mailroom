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
"""

from __future__ import annotations

import asyncio
from typing import Awaitable, Callable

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
