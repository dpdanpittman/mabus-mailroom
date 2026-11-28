"""A deliberately small Google Calendar REST client: two read calls, scope calendar.readonly.

* calendarList.list  (GET /users/me/calendarList)
* events.list        (GET /calendars/{calendarId}/events, single events expanded, ordered by start time)

There is no write call here at all; the server never asks for a calendar scope that could change anything.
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

    async def _get(self, path: str, params=None) -> dict:
        token = await self._get_token(False)
        resp = await self._http.get(f"{API}{path}", params=params, headers={"Authorization": f"Bearer {token}"})
        if resp.status_code == 401:
            # rejected before doing anything, and a read: safe to repeat once with a fresh access token
            token = await self._get_token(True)
            resp = await self._http.get(f"{API}{path}", params=params, headers={"Authorization": f"Bearer {token}"})
        if resp.status_code >= 400:
            try:
                msg = resp.json().get("error", {}).get("message", resp.reason_phrase)
            except ValueError:
                msg = resp.reason_phrase
            raise CalendarError(resp.status_code, str(msg)[:300])
        return resp.json() if resp.content else {}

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
        # one page only: up to max_results + 1 are kept so the caller can tell more existed (it shows max_results)
        items = data.get("items") or []
        return items[:max_results] + (items[max_results:max_results + 1] if data.get("nextPageToken") or
                                      len(items) > max_results else [])
