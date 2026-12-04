"""A deliberately small Google Drive REST client, scope drive.file only.

drive.file sees files the app itself created and files the user opened with it,
not the rest of the Drive (the same limit the claude.ai Drive connector has).

Calls used:

* files.list, files.get: read metadata of those files
* files.get?alt=media, files.export: read text content and Google Docs exports
* files.create / files.update (multipart upload): text content only
* files.copy, files.update ({"trashed": true}), permissions.create

There is no permanent delete anywhere in this client: trash only, and the owner
empties the trash in Drive. Writes are never retried on a 401: a mutation runs
at most once per tool call.
"""

from __future__ import annotations

import json
import secrets
from typing import Awaitable, Callable
from urllib.parse import quote

import httpx

API = "https://www.googleapis.com/drive/v3"
UPLOAD_API = "https://www.googleapis.com/upload/drive/v3"

FILE_FIELDS = "id,name,mimeType,size,createdTime,modifiedTime,webViewLink,trashed,owners(emailAddress)"


class DriveError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"Drive API {status}: {message}")
        self.status = status


TokenGetter = Callable[[bool], Awaitable[str]]


def _multipart(metadata: dict, mime_type: str, content: bytes) -> tuple[bytes, str]:
    boundary = "mabus-mailroom-" + secrets.token_hex(12)
    parts = [
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode()
        + json.dumps(metadata, ensure_ascii=False).encode("utf-8") + b"\r\n",
        f"--{boundary}\r\nContent-Type: {mime_type}\r\n\r\n".encode() + content + b"\r\n",
        f"--{boundary}--".encode(),
    ]
    return b"".join(parts), f"multipart/related; boundary={boundary}"


class DriveClient:
    def __init__(self, http: httpx.AsyncClient, get_token: TokenGetter):
        self._http = http
        self._get_token = get_token

    async def _request(self, method: str, url: str, *, params=None, json_body=None, data: bytes | None = None,
                       content_type: str | None = None, retry_auth: bool = True,
                       max_bytes: int | None = None) -> httpx.Response:
        headers = {"Authorization": f"Bearer {await self._get_token(False)}"}
        if content_type:
            headers["Content-Type"] = content_type
        for retry in (False, True):
            if retry:
                headers["Authorization"] = f"Bearer {await self._get_token(True)}"
            async with self._http.stream(method, url, params=params, json=json_body, content=data,
                                         headers=headers) as resp:
                if resp.status_code == 401 and retry_auth and not retry:
                    continue
                if resp.status_code >= 400:
                    raise DriveError(resp.status_code, resp.reason_phrase)
                if max_bytes is None:
                    await resp.aread()
                else:
                    body = bytearray()
                    async for chunk in resp.aiter_bytes(65536):
                        if len(chunk) > max_bytes - len(body):
                            raise DriveError(413, f"response larger than the {max_bytes}-byte cap")
                        body.extend(chunk)
                    return httpx.Response(resp.status_code, content=bytes(body))
                break
        return resp

    # ------------------------------------------------------------------ reads

    async def search(self, query: str, page_size: int) -> dict:
        resp = await self._request("GET", f"{API}/files", params={
            "q": query, "pageSize": page_size, "fields": f"nextPageToken,files({FILE_FIELDS})"})
        return resp.json() if resp.content else {}

    async def get_file(self, file_id: str) -> dict:
        resp = await self._request("GET", f"{API}/files/{quote(file_id, safe='')}",
                                   params={"fields": FILE_FIELDS})
        return resp.json() if resp.content else {}

    async def read_media(self, file_id: str, max_bytes: int) -> bytes:
        resp = await self._request("GET", f"{API}/files/{quote(file_id, safe='')}",
                                   params={"alt": "media"}, max_bytes=max_bytes)
        return resp.content

    async def export(self, file_id: str, mime_type: str, max_bytes: int) -> bytes:
        resp = await self._request("GET", f"{API}/files/{quote(file_id, safe='')}/export",
                                   params={"mimeType": mime_type}, max_bytes=max_bytes)
        return resp.content

    # ------------------------------------------------------------------ writes (never retried on 401)

    async def create_file(self, name: str, mime_type: str, content: bytes) -> dict:
        body, ctype = _multipart({"name": name}, mime_type, content)
        resp = await self._request("POST", f"{UPLOAD_API}/files", params={"uploadType": "multipart",
                                   "fields": FILE_FIELDS}, data=body, content_type=ctype, retry_auth=False)
        return resp.json() if resp.content else {}

    async def update_file(self, file_id: str, name: str | None, mime_type: str,
                          content: bytes | None) -> dict:
        if content is None:
            metadata = {"name": name} if name is not None else {}
            resp = await self._request("PATCH", f"{API}/files/{quote(file_id, safe='')}",
                                       params={"fields": FILE_FIELDS}, json_body=metadata, retry_auth=False)
        else:
            metadata = {"name": name} if name is not None else {"mimeType": mime_type}
            body, ctype = _multipart(metadata, mime_type, content)
            resp = await self._request("PATCH", f"{UPLOAD_API}/files/{quote(file_id, safe='')}",
                                       params={"uploadType": "multipart", "fields": FILE_FIELDS},
                                       data=body, content_type=ctype, retry_auth=False)
        return resp.json() if resp.content else {}

    async def copy_file(self, file_id: str, name: str | None) -> dict:
        resp = await self._request("POST", f"{API}/files/{quote(file_id, safe='')}/copy",
                                   params={"fields": FILE_FIELDS}, json_body=({"name": name} if name else {}),
                                   retry_auth=False)
        return resp.json() if resp.content else {}

    async def trash_file(self, file_id: str) -> dict:
        # trash, never a permanent delete: emptying the trash stays with the owner
        resp = await self._request("PATCH", f"{API}/files/{quote(file_id, safe='')}",
                                   params={"fields": FILE_FIELDS}, json_body={"trashed": True}, retry_auth=False)
        return resp.json() if resp.content else {}

    async def share_file(self, file_id: str, role: str, principal_type: str, email: str | None,
                         send_notification_email: bool) -> dict:
        body: dict = {"role": role, "type": principal_type}
        if email:
            body["emailAddress"] = email
        resp = await self._request("POST", f"{API}/files/{quote(file_id, safe='')}/permissions",
                                   params={"fields": "id,role,type,emailAddress",
                                           "sendNotificationEmail": str(send_notification_email).lower(),
                                           "transferOwnership": "false"},
                                   json_body=body, retry_auth=False)
        return resp.json() if resp.content else {}
