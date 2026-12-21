"""A local stand-in for meshpic.org, built from its web page's own requests.

Used by tests/othex/test_meshpic.py as an httpx.MockTransport, and by local
screenshot runs that swap it in for app.othex.meshpic._transport. It never
touches the network.
"""

from __future__ import annotations

import json
import re
import secrets
import string
from datetime import UTC, datetime, timedelta

import httpx

_ALPHABET = string.ascii_letters + string.digits
_ID_RE = re.compile(r"^/_ui/my-images/([A-Za-z0-9]+)$")


class MeshpicMock:
    """Session cookie + CSRF + upload/list/retention/delete, like meshpic.org."""

    def __init__(self) -> None:
        self.sessions: dict[str, str] = {}  # cookie -> csrf
        self.uploads: dict[str, dict] = {}  # short_id -> record
        self.requests: list[httpx.Request] = []
        self.bodies: list[bytes] = []  # uploaded file bytes, for tests
        self.fail_next: list[httpx.Response] = []  # canned answers, used first
        self.rotate_cookie_on_upload = True
        self.expire_csrf_once = False

    # ------------------------------------------------------------------ helpers

    def _new_id(self, n: int = 3) -> str:
        while True:
            short = "".join(secrets.choice(_ALPHABET) for _ in range(n))
            if short not in self.uploads:
                return short

    def _cookie(self, request: httpx.Request) -> str | None:
        raw = request.headers.get("cookie", "")
        for part in raw.split(";"):
            name, _, value = part.strip().partition("=")
            if name == "meshpic_session" and value in self.sessions:
                return value
        return None

    @staticmethod
    def _set_cookie(value: str) -> str:
        return (
            f"meshpic_session={value}; Domain=meshpic.org; Expires=Sun, 20 Jun 2027 00:00:00 GMT;"
            " Secure; HttpOnly; Path=/; SameSite=Lax"
        )

    def _new_session(self) -> tuple[str, str]:
        cookie = ".eJw" + secrets.token_urlsafe(24).replace("-", "a").replace("_", "b")
        csrf = secrets.token_hex(20)
        self.sessions[cookie] = csrf
        return cookie, csrf

    def _ui_ok(self, request: httpx.Request) -> str | None:
        """The session cookie if the request carries a valid CSRF + UI header."""
        cookie = self._cookie(request)
        if cookie is None:
            return None
        if request.headers.get("x-meshpic-ui") != "1":
            return None
        if request.headers.get("x-csrf-token") != self.sessions[cookie]:
            return None
        return cookie

    @staticmethod
    def _forbidden() -> httpx.Response:
        return httpx.Response(
            403,
            text="<!doctype html><title>403 Forbidden</title><h1>Forbidden</h1>",
            headers={"content-type": "text/html"},
        )

    # ------------------------------------------------------------------ handler

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.fail_next:
            return self.fail_next.pop(0)
        if request.url.host != "meshpic.org" or request.url.scheme != "https":
            return httpx.Response(599, text="mock: wrong host")
        path, method = request.url.path, request.method

        if method == "GET" and path == "/":
            cookie = self._cookie(request)
            headers = {"content-type": "text/html; charset=utf-8"}
            if cookie is None:
                cookie, csrf = self._new_session()
                headers["set-cookie"] = self._set_cookie(cookie)
            csrf = self.sessions[cookie]
            html = (
                '<!doctype html><html><head><meta charset="utf-8">'
                f'<meta name="csrf-token" content="{csrf}"></head>'
                '<body><form id="upload-form" data-max-files="10"></form></body></html>'
            )
            return httpx.Response(200, text=html, headers=headers)

        if method == "POST" and path == "/upload":
            cookie = self._ui_ok(request)
            if cookie is None:
                return httpx.Response(400, json={"error": "CSRF token missing or invalid."})
            if self.expire_csrf_once:
                self.expire_csrf_once = False
                self.sessions[cookie] = secrets.token_hex(20)
                return httpx.Response(400, json={"error": "The CSRF session token is missing."})
            body = request.content
            ctype = request.headers.get("content-type", "")
            if not ctype.startswith("multipart/form-data") or b'name="file"' not in body:
                return httpx.Response(400, json={"error": "No file uploaded."})
            boundary = ctype.split("boundary=")[1].encode()
            part = body.split(b"--" + boundary)[1]
            _head, _sep, data = part.partition(b"\r\n\r\n")
            data = data[: -len(b"\r\n")] if data.endswith(b"\r\n") else data
            if len(data) > 10 * 1024 * 1024:
                return httpx.Response(413, json={"error": "File too large."})
            self.bodies.append(data)
            short, image_id = self._new_id(), self._new_id()
            expires = datetime.now(UTC) + timedelta(hours=24)
            self.uploads[short] = {
                "owner": cookie,
                "expires_at": expires,
                "retention_hours": 24,
                "images": [image_id],
                "views": 0,
            }
            headers = {}
            if self.rotate_cookie_on_upload:
                # meshpic's session lives in the cookie, so it changes on upload.
                csrf = self.sessions.pop(cookie)
                cookie = cookie + "x"
                self.sessions[cookie] = csrf
                for rec in self.uploads.values():
                    if rec["owner"] == cookie[:-1]:
                        rec["owner"] = cookie
                headers["set-cookie"] = self._set_cookie(cookie)
            return httpx.Response(
                201,
                json={
                    "short_id": short,
                    "expires_at": expires.isoformat(),
                    "image_count": 1,
                    "images": [{"id": image_id, "url": f"/image/{short}/{image_id}"}],
                    "view_count": 0,
                },
                headers=headers,
            )

        if path == "/_ui/my-images" and method == "GET":
            cookie = self._ui_ok(request)
            if cookie is None:
                return self._forbidden()
            images = [
                {
                    "short_id": short,
                    "expires_at": rec["expires_at"].isoformat(),
                    "retention_hours": rec["retention_hours"],
                    "image_count": len(rec["images"]),
                    "view_count": rec["views"],
                }
                for short, rec in self.uploads.items()
                if rec["owner"] == cookie
            ]
            return httpx.Response(
                200, json={"images": images, "retention_options": [1, 6, 24, 72, 168]}
            )

        m = _ID_RE.match(path)
        if m:
            cookie = self._ui_ok(request)
            if cookie is None:
                return self._forbidden()
            rec = self.uploads.get(m.group(1))
            if rec is None or rec["owner"] != cookie:
                return httpx.Response(404, json={"error": "Not found."})
            if method == "PATCH":
                hours = json.loads(request.content or b"{}").get("retention_hours")
                if hours not in (1, 6, 24, 72, 168):
                    return httpx.Response(400, json={"error": "Invalid retention."})
                rec["retention_hours"] = hours
                rec["expires_at"] = datetime.now(UTC) + timedelta(hours=hours)
                return httpx.Response(200, json={"expires_at": rec["expires_at"].isoformat()})
            if method == "DELETE":
                del self.uploads[m.group(1)]
                return httpx.Response(200, json={"deleted": True})

        return httpx.Response(404, text="Not Found")
