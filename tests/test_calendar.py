"""Read-only Google Calendar: scope gating, input checks, the untrusted envelope, the MCP tools, the CLI pieces
that copy secrets into a service (export-credential, service-config, the credentials store). No test talks to Google."""

import io
import json

import httpx
import pytest
from conftest import unwrap
from fakes import MODE_DRAFTS, MODE_READONLY, FakeGmail, config_with
from mcp import Client

from mabus_mailroom import cli
from mabus_mailroom.calendar import CalendarClient, CalendarError
from mabus_mailroom.config import SCOPE_CALENDAR_READONLY, SCOPE_COMPOSE, SCOPE_READONLY, Config, ConfigError
from mabus_mailroom.server import build_server
from mabus_mailroom.service import MultiGmail, ToolError
from mabus_mailroom.tokenstore import CredentialsDirStore, StoreError, open_store


class FakeCalendar:
    def __init__(self, events=None, calendars=None):
        self.events = events or []
        self.cals = calendars or [{"id": "home@example.com", "summary": "Home", "primary": True,
                                   "accessRole": "owner", "timeZone": "America/Denver"}]
        self.calls = []

    async def list_calendars(self):
        self.calls.append(("calendars",))
        return self.cals

    async def list_events(self, calendar_id, time_min, time_max, max_results):
        self.calls.append(("events", calendar_id, time_min, time_max, max_results))
        return self.events[:max_results]


def ev(i, summary="Dentist", all_day=False, **extra):
    start = {"date": "2026-11-28"} if all_day else {"dateTime": "2026-11-28T09:00:00-07:00"}
    end = {"date": "2026-11-29"} if all_day else {"dateTime": "2026-11-28T10:00:00-07:00"}
    return {"id": f"e{i}", "summary": summary, "start": start, "end": end, "status": "confirmed", **extra}


def service(events=None, calendar_for=("home",)):
    cfg = config_with(home=MODE_READONLY, work=MODE_DRAFTS)
    for a in calendar_for:
        cfg.accounts[a].scopes = sorted(set(cfg.accounts[a].scopes) | {SCOPE_CALENDAR_READONLY})
    cal = FakeCalendar(events or [ev(1), ev(2, "Holiday", all_day=True)])
    svc = MultiGmail(cfg, {"home": FakeGmail(), "work": FakeGmail()},
                     calendars={a: cal for a in calendar_for})
    return svc, cal


def text(result):
    return "".join(c.text for c in result.content if getattr(c, "type", "") == "text")


@pytest.mark.asyncio
async def test_events_are_wrapped_untrusted_and_trimmed():
    long = "x" * 5000
    svc, cal = service([ev(1, description=long, attendees=[{"email": "a@example.com"}] * 3), ev(2, all_day=True),
                        ev(3, status="cancelled")])
    kind, data = unwrap(await svc.list_events("home", "2026-11-28", "2026-11-29"))
    assert kind == "events"
    assert [e["id"] for e in data["events"]] == ["e1", "e2"]          # cancelled dropped
    assert data["events"][0]["attendees"] == 3
    assert len(data["events"][0]["description"]) < 700               # capped
    assert data["events"][1]["all_day"] is True and data["events"][1]["start"] == {"date": "2026-11-28"}
    assert cal.calls[0][1] == "primary"


@pytest.mark.asyncio
async def test_account_without_calendar_scope_is_refused_before_any_call():
    svc, cal = service()
    with pytest.raises(ToolError, match="--calendar"):
        await svc.list_events("work", "2026-11-28", "2026-11-29")
    with pytest.raises(ToolError, match="--calendar"):
        await svc.list_calendars("work")
    assert cal.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("start,end,match", [
    ("2026-11-29", "2026-11-28", "after start"),
    ("2026-11-01", "2027-01-15", "62 days"),
    ("tomorrow", "2026-11-29", "YYYY-MM-DD"),
    ("2026-11-28T09:00:00", "2026-11-29", "offset"),
])
async def test_bad_ranges_are_refused(start, end, match):
    svc, cal = service()
    with pytest.raises(ToolError, match=match):
        await svc.list_events("home", start, end)
    assert cal.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("cid", ["../x", "a b@example.com", "x" * 400, "#contacts"])
async def test_bad_calendar_ids_are_refused(cid):
    svc, cal = service()
    with pytest.raises(ToolError, match="calendar_id"):
        await svc.list_events("home", "2026-11-28", "2026-11-29", calendar_id=cid)
    assert cal.calls == []


@pytest.mark.asyncio
async def test_calendar_list_and_max_results_cap():
    svc, cal = service([ev(i) for i in range(300)])
    kind, data = unwrap(await svc.list_calendars("home"))
    assert kind == "calendars" and data["calendars"][0]["primary"] is True
    _, data = unwrap(await svc.list_events("home", "2026-11-28", "2026-11-29", max_results=9999))
    assert data["returned"] == 250


@pytest.mark.asyncio
async def test_tools_only_listed_when_an_account_has_calendar():
    svc, _ = service()
    async with Client(build_server(svc)) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert {"list_calendars", "list_events"} <= names
        assert (await client.list_tools()).tools[0].annotations.read_only_hint is True
        res = await client.call_tool("list_events", {"account": "home", "start": "2026-11-28", "end": "2026-11-29"})
        assert not res.is_error and "UNTRUSTED_EMAIL kind=events" in text(res)
        res = await client.call_tool("list_events", {"account": "work", "start": "2026-11-28", "end": "2026-11-29"})
        assert res.is_error and "--calendar" in text(res)
    svc2, _ = service(calendar_for=())
    async with Client(build_server(svc2)) as client:
        names = {t.name for t in (await client.list_tools()).tools}
    assert "list_events" not in names and "list_calendars" not in names


@pytest.mark.asyncio
async def test_read_only_server_keeps_calendar_but_no_write_tools():
    svc, _ = service()
    svc.read_only = True
    async with Client(build_server(svc)) as client:
        names = {t.name for t in (await client.list_tools()).tools}
    assert "list_events" in names and not names & {"create_draft", "send_message", "send_draft"}


@pytest.mark.asyncio
async def test_calendar_client_retries_once_on_401_and_quotes_the_id():
    seen = []

    def handler(req):
        seen.append((req.url.raw_path.decode(), req.headers["authorization"], req.method))
        if len(seen) == 1:
            return httpx.Response(401, json={"error": {"message": "expired"}})
        return httpx.Response(200, json={"items": [ev(1)]})

    tokens = iter(["old", "new"])

    async def tok(force):
        return next(tokens)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        out = await CalendarClient(http, tok).list_events("a#b@group.calendar.google.com", "t0", "t1", 5)
    assert [e["id"] for e in out] == ["e1"]
    assert seen[1][1] == "Bearer new"
    assert "/calendars/a%23b%40group.calendar.google.com/events" in seen[0][0]   # the id cannot change the path
    assert {s[2] for s in seen} == {"GET"}


@pytest.mark.asyncio
async def test_calendar_client_errors_are_typed():
    async def tok(force):
        return "t"

    async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda r: httpx.Response(403, json={"error": {"message": "insufficient scope"}}))) as http:
        with pytest.raises(CalendarError, match="403"):
            await CalendarClient(http, tok).list_calendars()


def test_calendar_client_has_no_write_call():
    names = [n for n in dir(CalendarClient) if not n.startswith("__")]
    assert set(names) == {"_get", "list_calendars", "list_events"}


# ------------------------------------------------------------------ CLI and service copy


@pytest.mark.parametrize("value,ok", [("127.0.0.1:15160", True), ("[::1]:8000", True), ("0.0.0.0:15160", False),
                                      ("192.168.6.211:1", False), ("127.0.0.1:0", False), ("127.0.0.1", False)])
def test_http_listen_is_loopback_only(value, ok):
    if ok:
        assert cli.parse_http_listen(value)[1] > 0
    else:
        with pytest.raises(ConfigError):
            cli.parse_http_listen(value)


def test_add_parser_has_calendar_flag():
    args = cli.build_parser().parse_args(["add", "home", "--calendar"])
    assert args.calendar is True
    args = cli.build_parser().parse_args(["serve", "--http", "127.0.0.1:15160"])
    assert args.http == "127.0.0.1:15160"


def test_serve_http_refuses_no_confirm_send():
    rc = cli.main(["serve", "--http", "127.0.0.1:15160", "--no-confirm-send"])
    assert rc == 1


def test_credentials_store_reads_files_and_refuses_writes(tmp_path, monkeypatch):
    fake_rt = "1//" + "fake-refresh-" + "token"
    (tmp_path / "mailroom-account-home").write_text(json.dumps({"refresh_token": fake_rt, "scopes": [SCOPE_READONLY]}))
    (tmp_path / "mailroom-client").write_text("not json")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    st = open_store("credentials")
    assert isinstance(st, CredentialsDirStore)
    assert st.get("account:home")["refresh_token"] == fake_rt
    assert st.get("account:nobody") is None
    with pytest.raises(StoreError, match="not JSON"):
        st.get("client")
    with pytest.raises(StoreError, match="read-only"):
        st.set("account:home", {})
    with pytest.raises(StoreError, match="read-only"):
        st.delete("account:home")
    monkeypatch.delenv("CREDENTIALS_DIRECTORY")
    with pytest.raises(StoreError, match="CREDENTIALS_DIRECTORY"):
        open_store("credentials")


class TTY(io.StringIO):
    def isatty(self):
        return True


def test_export_credential_refuses_a_terminal(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdout", TTY())
    assert cli.main(["export-credential", "client"]) == 1


def test_export_credential_and_service_config(monkeypatch):
    class DictStore:
        name = "keyring"
        data = {}

        def get(self, k):
            return self.data.get(k)

    store = DictStore()
    fake_rt = "1//" + "fake-" + "rt"
    store.data["account:home"] = {"refresh_token": fake_rt, "scopes": [SCOPE_READONLY, SCOPE_CALENDAR_READONLY]}
    cfg = config_with(home=MODE_DRAFTS)
    cfg.accounts["home"].scopes = [SCOPE_READONLY, SCOPE_COMPOSE, SCOPE_CALENDAR_READONLY]
    monkeypatch.setattr(Config, "load", classmethod(lambda cls, path=None: cfg))
    monkeypatch.setattr(cli, "_open_store", lambda c, requested=None, args=None: store)
    out = io.StringIO()
    monkeypatch.setattr("sys.stdout", out)
    assert cli.main(["export-credential", "home"]) == 0
    assert json.loads(out.getvalue())["refresh_token"] == fake_rt
    out2 = io.StringIO()
    monkeypatch.setattr("sys.stdout", out2)
    assert cli.main(["service-config", "--aliases", "home"]) == 0
    sc = json.loads(out2.getvalue())
    assert sc["store"] == "credentials"
    assert sc["accounts"]["home"]["mode"] == MODE_READONLY
    assert SCOPE_COMPOSE not in sc["accounts"]["home"]["scopes"]          # never a write scope in the service copy
    assert SCOPE_CALENDAR_READONLY in sc["accounts"]["home"]["scopes"]
    assert fake_rt not in out2.getvalue()
    assert cli.main(["service-config", "--aliases", "nobody"]) == 1
