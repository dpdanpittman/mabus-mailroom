"""A deliberately small Google Calendar REST client.

Reads (scope calendar.readonly, or calendar.events which also covers them):

* calendarList.list  (GET /users/me/calendarList)
* events.list        (GET /calendars/{calendarId}/events, single events expanded, ordered by start time)
* events.get         (GET /calendars/{calendarId}/events/{eventId})

Writes, only for accounts added with `--calendar-write` (scope calendar.events):

* events.insert / events.patch / events.delete

Writes are never retried on a 401: a mutation runs at most once per tool call.
"""

from __future__ import annotations

from typing import Awaitable, Callable
from urllib.parse import quote

import httpx

API = "https://www.googleapis.com/calendar/v3"


class CalendarError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"Calendar API {status}: {message}")
        self.status = status


TokenGetter = Callable[[bool], Awaitable[str]]


class CalendarList(list):
    """list_calendars' answer; truncated is True when Google had more pages than were read."""
    truncated = False


class CalendarClient:
    def __init__(self, http: httpx.AsyncClient, get_token: TokenGetter):
        self._http = http
        self._get_token = get_token

    async def _request(self, method: str, path: str, params=None, json=None, retry_auth: bool = True) -> dict:
        token = await self._get_token(False)
        resp = await self._http.request(method, f"{API}{path}", params=params, json=json,
                                        headers={"Authorization": f"Bearer {token}"})
        if resp.status_code == 401 and retry_auth:
            # rejected before doing anything, and a read: safe to repeat once with a fresh access token
            token = await self._get_token(True)
            resp = await self._http.request(method, f"{API}{path}", params=params, json=json,
                                            headers={"Authorization": f"Bearer {token}"})
        if resp.status_code >= 400:
            try:
                msg = resp.json().get("error", {}).get("message", resp.reason_phrase)
            except ValueError:
                msg = resp.reason_phrase
            raise CalendarError(resp.status_code, str(msg)[:300])
        return resp.json() if resp.content else {}

    async def _get(self, path: str, params=None) -> dict:
        return await self._request("GET", path, params=params)

    async def list_calendars(self) -> list[dict]:
        out = CalendarList()
        params: dict = {"maxResults": 250}
        for _ in range(4):   # at most 1,000 calendars; nobody has more
            data = await self._get("/users/me/calendarList", params)
            out += data.get("items") or []
            if not data.get("nextPageToken"):
                break
            params = {"maxResults": 250, "pageToken": data["nextPageToken"]}
        else:
            out.truncated = True
        return out

    async def list_events(self, calendar_id: str, time_min: str, time_max: str, max_results: int) -> list[dict]:
        params = {"timeMin": time_min, "timeMax": time_max, "singleEvents": "true", "orderBy": "startTime",
                  "maxResults": max_results}
        data = await self._get(f"/calendars/{quote(calendar_id, safe='')}/events", params)
        # one page only; truncated says Google had more (a next page) than this answer carries
        items = data.get("items") or []
        out = CalendarList(items[:max_results])
        out.truncated = bool(data.get("nextPageToken")) or len(items) > max_results
        return out

    # ------------------------------------------------------------------ writes (calendar.events)

    async def get_event(self, calendar_id: str, event_id: str) -> dict:
        return await self._get(f"/calendars/{quote(calendar_id, safe='')}/events/{quote(event_id, safe='')}")

    async def create_event(self, calendar_id: str, body: dict, send_updates: str = "none") -> dict:
        # Never retried: a mutation runs at most once per tool call.
        return await self._request("POST", f"/calendars/{quote(calendar_id, safe='')}/events",
                                   params={"sendUpdates": send_updates}, json=body, retry_auth=False)

    async def patch_event(self, calendar_id: str, event_id: str, body: dict, send_updates: str = "none") -> dict:
        return await self._request("PATCH",
                                   f"/calendars/{quote(calendar_id, safe='')}/events/{quote(event_id, safe='')}",
                                   params={"sendUpdates": send_updates}, json=body, retry_auth=False)

    async def delete_event(self, calendar_id: str, event_id: str, send_updates: str = "none") -> dict:
        return await self._request("DELETE",
                                   f"/calendars/{quote(calendar_id, safe='')}/events/{quote(event_id, safe='')}",
                                   params={"sendUpdates": send_updates}, retry_auth=False)

