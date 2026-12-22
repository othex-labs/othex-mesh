"""Othex: paste an image in the composer, get a short meshpic.org link.

meshpic.org is a third-party image host for mesh users. It has no documented
API, so this module speaks the same requests its own web page makes
(observed in December 2026, see docs/OTHEX.md "Images (meshpic)"):

- ``GET /`` gives the ``meshpic_session`` cookie and a CSRF token in
  ``<meta name="csrf-token">``.
- ``POST /upload`` (multipart, field ``file``; headers ``X-CSRF-Token`` and
  ``X-Meshpic-UI: 1``) answers ``{"short_id", "expires_at", "images": [...]}``.
  The link is ``https://meshpic.org/<short_id>``.
- ``PATCH /_ui/my-images/<short_id>`` ``{"retention_hours": n}`` sets the
  lifetime (1, 6, 24, 72 or 168 hours; 24 is the default).
- ``GET /_ui/my-images`` lists this session's uploads, ``DELETE
  /_ui/my-images/<short_id>`` deletes one.

The browser never talks to meshpic for uploads: it sends the already cleaned
image here, and this server forwards it. meshpic's session cookie stays on the
server (``~/.config/othex-mesh/meshpic-session.json``, mode 600, outside the
repo), so "My uploads" and Delete keep working across devices.

Safety:
- Every request goes to the fixed origin ``BASE_URL``; nothing from a request
  chooses the host. Short ids are checked against a strict pattern before they
  become part of a path, and redirects are never followed.
- Bodies are capped (image 10 MiB, answers 512 KiB), content types are checked
  by their magic bytes, and every call has a deadline.
- Image bytes, the cookie and the CSRF token are never logged. httpcore's
  debug trace (which prints response headers, so ``Set-Cookie``) is kept off.
- Images that still carry metadata (EXIF, GPS, XMP, comments, text) are
  refused here too, not only cleaned in the browser.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import stat
import struct
import time
import zlib
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn

import httpx
from fastapi import APIRouter, HTTPException, Query, Request

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/meshpic", tags=["othex"])

BASE_URL = "https://meshpic.org"
LINK_PREFIX = "https://meshpic.org/"
USER_AGENT = "OthexMesh/1.0 (+self-hosted)"

MAX_IMAGE_BYTES = 10 * 1024 * 1024  # meshpic's own cap
MAX_ANSWER_BYTES = 512 * 1024
RETENTION_HOURS = (1, 6, 24, 72, 168)
DEFAULT_RETENTION_HOURS = 24
CSRF_MAX_AGE_SECONDS = 600
UPLOAD_DEADLINE_SECONDS = 90.0
RETENTION_DEADLINE_SECONDS = 25.0
BODY_DEADLINE_SECONDS = 60.0
CALL_DEADLINE_SECONDS = 20.0
MAX_LISTED = 200
MAX_UPLOADS_WAITING = 2  # one running + one queued; more are turned away before reading
# A loop in a client (or a stuck key) must not flood a free service.
UPLOADS_PER_HOUR = 20

TIMEOUT = httpx.Timeout(connect=10.0, read=30.0, write=60.0, pool=10.0)

SHORT_ID_RE = re.compile(r"^[A-Za-z0-9]{1,32}$")
_COOKIE_VALUE_RE = re.compile(r"^[A-Za-z0-9._\-]{1,4096}$")
_CSRF_RE = re.compile(r"^[A-Za-z0-9._\-]{8,256}$")
_META_RE = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)
_ATTR_RE = re.compile(r"""([\w-]+)\s*=\s*(["'])(.*?)\2""", re.DOTALL)
_SET_COOKIE_RE = re.compile(r"^\s*meshpic_session=([^;]*)(.*)$", re.IGNORECASE | re.DOTALL)

ALLOWED_TYPES = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/gif": "gif",
    "image/webp": "webp",
}

# Tests set an httpx.MockTransport here.
_transport: httpx.AsyncBaseTransport | None = None


class MeshpicError(Exception):
    """A failure with the status and plain-language detail this API answers."""

    def __init__(self, status: int, detail: str, *, csrf: bool = False):
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.csrf = csrf  # meshpic refused the session or token; a fresh one may help


# --------------------------------------------------------------------------- state


def state_path() -> Path:
    custom = os.environ.get("MESHCORE_OTHEX_MESHPIC_STATE", "").strip()
    if custom:
        return Path(custom)
    return Path.home() / ".config" / "othex-mesh" / "meshpic-session.json"


class _Session:
    def __init__(self) -> None:
        self.cookie: str | None = None
        self.loaded = False
        self.csrf: str | None = None
        self.csrf_at = 0.0
        self.lock = asyncio.Lock()
        self.upload_times: list[float] = []
        self.uploads_waiting = 0


_session = _Session()


def reset_for_tests() -> None:
    global _session
    _session = _Session()


def _load_cookie() -> str | None:
    path = state_path()
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        logger.warning("meshpic session file unreadable: %s", exc.__class__.__name__)
        return None
    if not stat.S_ISREG(info.st_mode):
        logger.warning("meshpic session file is not a regular file; ignored")
        return None
    # Windows has no Unix permission bits (st_mode reads 0o666 for any writable
    # file), so the group/other check only makes sense elsewhere.
    if os.name != "nt" and info.st_mode & 0o077:
        try:
            os.chmod(path, 0o600)
            logger.warning("meshpic session file was readable by others; set to 600")
        except OSError:
            logger.warning("meshpic session file is readable by others and could not be fixed")
            return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("meshpic session file could not be read; starting a new session")
        return None
    value = data.get("cookie") if isinstance(data, dict) else None
    if isinstance(value, str) and _COOKIE_VALUE_RE.match(value):
        return value
    return None


def _save_cookie(value: str | None) -> None:
    """Write the cookie atomically, mode 600. A folder made for it gets mode 700."""
    path = state_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    payload = json.dumps({"cookie": value, "saved_at": int(time.time())})
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_TRUNC
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_BINARY", 0)  # Windows: no newline translation under the text layer
    )
    fd = os.open(tmp, flags, 0o600)
    try:
        if hasattr(os, "fchmod"):  # not on Windows, where the mode bits do not apply
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fd = -1
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
    finally:
        if fd != -1:
            os.close(fd)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def _current_cookie() -> str | None:
    if not _session.loaded:
        _session.cookie = _load_cookie()
        _session.loaded = True
    return _session.cookie


def _take_cookie(resp: httpx.Response) -> None:
    """Keep meshpic's newest session cookie (it may change on any answer)."""
    for header in resp.headers.get_list("set-cookie"):
        m = _SET_COOKIE_RE.match(header)
        if not m:
            continue
        value, attrs = m.group(1).strip().strip('"'), m.group(2).lower()
        cleared = not value or "max-age=0" in attrs.replace(" ", "")
        if cleared:
            new: str | None = None
        elif _COOKIE_VALUE_RE.match(value):
            new = value
        else:
            logger.warning("meshpic sent a session cookie in an unexpected form; ignored")
            continue
        if new != _session.cookie:
            _session.cookie = new
            _session.loaded = True
            try:
                _save_cookie(new)
            except OSError as exc:
                # The session still works for this process; only a restart loses it.
                logger.warning("meshpic session could not be saved: %s", exc.__class__.__name__)


# --------------------------------------------------------------------------- HTTP


def _quiet_transport_logs() -> None:
    # httpcore's DEBUG trace logs whole response headers (meshpic's Set-Cookie)
    # and those reach the app's recent-log buffer. Keep it at INFO or above.
    trace = logging.getLogger("httpcore")
    if trace.getEffectiveLevel() < logging.INFO:
        trace.setLevel(logging.INFO)


def _client() -> httpx.AsyncClient:
    _quiet_transport_logs()
    return httpx.AsyncClient(
        base_url=BASE_URL,
        timeout=TIMEOUT,
        follow_redirects=False,
        transport=_transport,
        headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"},
        trust_env=False,
    )


def _headers(*, csrf: str | None, accept: str = "application/json") -> dict[str, str]:
    headers = {
        "Accept": accept,
        "Origin": BASE_URL,
        "Referer": BASE_URL + "/",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Dest": "empty",
    }
    if csrf:
        headers["X-CSRF-Token"] = csrf
        headers["X-Meshpic-UI"] = "1"
    cookie = _current_cookie()
    if cookie:
        headers["Cookie"] = f"meshpic_session={cookie}"
    return headers


async def _send(
    method: str, path: str, *, headers: dict[str, str], **kwargs: Any
) -> tuple[httpx.Response, bytes]:
    """One request to BASE_URL + path. The answer body is capped."""
    if not path.startswith("/") or path.startswith("//") or "\\" in path:
        raise MeshpicError(500, "Bad meshpic path.")
    try:
        async with _client() as client:
            async with client.stream(method, path, headers=headers, **kwargs) as resp:
                declared = resp.headers.get("content-length", "")
                if declared.isdigit() and int(declared) > MAX_ANSWER_BYTES:
                    raise MeshpicError(502, "meshpic sent an answer that was too large.")
                coding = resp.headers.get("content-encoding", "identity").strip().lower()
                if coding in ("", "identity"):
                    inflate = None
                elif coding in ("gzip", "deflate"):
                    # Unpacked here, chunk by chunk, so a small packed answer
                    # cannot grow past the cap.
                    inflate = zlib.decompressobj(zlib.MAX_WBITS | 32)
                else:
                    raise MeshpicError(502, "meshpic.org sent an answer Othex does not understand.")
                body = bytearray()
                too_big = MeshpicError(502, "meshpic sent an answer that was too large.")
                if resp.is_stream_consumed:
                    # Already read and unpacked by the transport (test transports only;
                    # the network transport always streams).
                    if len(resp.content) > MAX_ANSWER_BYTES:
                        raise too_big
                    _take_cookie(resp)
                    return resp, resp.content
                async for raw in resp.aiter_raw():
                    if inflate is None:
                        chunk = raw
                    else:
                        try:
                            chunk = inflate.decompress(raw, MAX_ANSWER_BYTES + 1 - len(body))
                        except zlib.error as exc:
                            raise MeshpicError(
                                502, "meshpic.org sent an answer Othex does not understand."
                            ) from exc
                        if inflate.unconsumed_tail:
                            raise too_big
                    if len(body) + len(chunk) > MAX_ANSWER_BYTES:
                        raise too_big
                    body += chunk
                _take_cookie(resp)
                return resp, bytes(body)
    except httpx.TimeoutException as exc:
        raise MeshpicError(504, "meshpic.org did not answer in time. Try again.") from exc
    except httpx.HTTPError as exc:
        logger.info("meshpic %s %s failed: %s", method, path.split("/")[1], exc.__class__.__name__)
        raise MeshpicError(504, "Could not reach meshpic.org. Try again later.") from exc


def _error_for(status: int, body: bytes, *, upload: bool) -> MeshpicError:
    text = body[:400].decode("utf-8", "replace").lower()
    csrf = "csrf" in text or "session" in text
    if status == 429:
        return MeshpicError(429, "meshpic.org says too many uploads. Try again later.")
    if status == 413:
        return MeshpicError(413, "meshpic.org says the image is too large (max 10 MB).")
    if status in (401, 403):
        return MeshpicError(502, "meshpic.org refused the request.", csrf=True)
    if status in (400, 415) and csrf:
        return MeshpicError(502, "meshpic.org refused the request.", csrf=True)
    if status in (400, 415) and upload:
        return MeshpicError(415, "meshpic.org did not accept this image.")
    if status == 404:
        return MeshpicError(404, "Not found on meshpic.org (it may have expired).")
    if 500 <= status < 600:
        return MeshpicError(502, "meshpic.org is having trouble. Try again later.")
    return MeshpicError(502, f"meshpic.org answered unexpectedly ({status}).")


def _parse_csrf(html: str) -> str | None:
    for tag in _META_RE.findall(html):
        attrs = {k.lower(): v for k, _q, v in _ATTR_RE.findall(tag)}
        if attrs.get("name") == "csrf-token":
            token = attrs.get("content", "")
            return token if _CSRF_RE.match(token) else None
    return None


async def _csrf(*, fresh: bool = False) -> str:
    """meshpic's CSRF token for this session (opens a session the first time)."""
    if not fresh and _session.csrf and time.monotonic() - _session.csrf_at < CSRF_MAX_AGE_SECONDS:
        return _session.csrf
    resp, body = await _send("GET", "/", headers=_headers(csrf=None, accept="text/html"))
    if resp.status_code != 200:
        raise _error_for(resp.status_code, body, upload=False)
    token = _parse_csrf(body.decode("utf-8", "replace"))
    if not token or not _session.cookie:
        raise MeshpicError(
            502, "meshpic.org changed how uploads work. Uploads are off until Othex is updated."
        )
    _session.csrf = token
    _session.csrf_at = time.monotonic()
    return token


async def _call(
    method: str,
    path: str,
    *,
    upload: bool = False,
    ok: tuple[int, ...] = (200, 201, 204),
    **kwargs: Any,
) -> tuple[int, bytes]:
    """A CSRF-protected call. A refused session or token is renewed once."""
    for attempt in (0, 1):
        token = await _csrf(fresh=attempt == 1)
        resp, body = await _send(method, path, headers=_headers(csrf=token), **kwargs)
        if resp.status_code in ok:
            return resp.status_code, body
        err = _error_for(resp.status_code, body, upload=upload)
        if err.csrf and attempt == 0:
            logger.info("meshpic refused the session token; renewing it once")
            _session.csrf = None
            continue
        raise err
    raise MeshpicError(502, "meshpic.org refused the request.")  # pragma: no cover


def _json(body: bytes) -> Any:
    try:
        return json.loads(body)
    except ValueError as exc:
        raise MeshpicError(502, "meshpic.org sent an answer Othex does not understand.") from exc


def _iso(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value < 10**9 else None


def link_for(short_id: str) -> str:
    return LINK_PREFIX + short_id


# --------------------------------------------------------------------------- images


def sniff_type(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _jpeg_has_metadata(data: bytes) -> bool:
    i = 2
    while i + 4 <= len(data):
        if data[i] != 0xFF:
            return True  # not a clean segment walk: refuse
        while i < len(data) and data[i] == 0xFF:
            i += 1
        if i >= len(data):
            return True
        marker = data[i]
        i += 1
        if marker == 0xD9 or marker == 0xDA:
            return False
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            continue
        if i + 2 > len(data):
            return True
        length = struct.unpack(">H", data[i : i + 2])[0]
        seg = data[i + 2 : i + length]
        if marker == 0xFE or 0xE1 <= marker <= 0xEF:
            return True
        if marker == 0xE0 and (
            not seg.startswith(b"JFIF\0") or (len(seg) >= 14 and (seg[12] or seg[13]))
        ):
            return True
        i += length
    return True


_PNG_META = {b"eXIf", b"tEXt", b"zTXt", b"iTXt", b"tIME", b"iCCP"}


def _png_has_metadata(data: bytes) -> bool:
    i = 8
    while i + 8 <= len(data):
        length = struct.unpack(">I", data[i : i + 4])[0]
        kind = data[i + 4 : i + 8]
        if kind in _PNG_META:
            return True
        if kind == b"IEND":
            return False
        i += 12 + length
    return True


def _webp_has_metadata(data: bytes) -> bool:
    i = 12
    while i + 8 <= len(data):
        kind = data[i : i + 4]
        length = struct.unpack("<I", data[i + 4 : i + 8])[0]
        if kind in (b"EXIF", b"XMP ", b"ICCP"):
            return True
        if kind == b"VP8X" and i + 8 < len(data) and data[i + 8] & 0x2C:
            return True
        i += 8 + length + (length & 1)
    return False


def _gif_has_metadata(data: bytes) -> bool:
    if len(data) < 13:
        return True
    i = 13
    if data[10] & 0x80:
        i += 3 * (1 << ((data[10] & 0x07) + 1))
    loops = 0
    while i < len(data):
        tag = data[i]
        if tag == 0x3B:
            return False
        if tag == 0x21 and i + 1 < len(data):
            label, start = data[i + 1], i
            i += 2
            while i < len(data) and data[i] != 0:
                i += 1 + data[i]
            i += 1
            block = data[start:i]
            if label == 0xF9 and len(block) == 8 and block[2] == 4:
                continue
            if (
                label == 0xFF
                and len(block) == 19
                and block[2:14] == b"\x0bNETSCAPE2.0"
                and block[14:16] == b"\x03\x01"
            ):
                loops += 1
                if loops == 1:
                    continue
            return True
        elif tag == 0x2C and i + 10 <= len(data):
            packed = data[i + 9]
            i += 10
            if packed & 0x80:
                i += 3 * (1 << ((packed & 0x07) + 1))
            i += 1  # LZW minimum code size
            while i < len(data) and data[i] != 0:
                i += 1 + data[i]
            i += 1
        else:
            return True
    return True


def has_metadata(data: bytes, content_type: str) -> bool:
    """True when the image still carries EXIF/GPS/XMP/comments/text (or cannot be walked)."""
    try:
        if content_type == "image/jpeg":
            return _jpeg_has_metadata(data)
        if content_type == "image/png":
            return _png_has_metadata(data)
        if content_type == "image/webp":
            return _webp_has_metadata(data)
        if content_type == "image/gif":
            return _gif_has_metadata(data)
    except (IndexError, struct.error):
        return True
    return True


def _check_rate() -> None:
    now = time.monotonic()
    _session.upload_times = [t for t in _session.upload_times if now - t < 3600]
    if len(_session.upload_times) >= UPLOADS_PER_HOUR:
        raise MeshpicError(
            429,
            f"Upload limit reached ({UPLOADS_PER_HOUR} an hour from this app). Try again later.",
        )


async def _read_body(request: Request) -> bytes:
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_IMAGE_BYTES:
        raise MeshpicError(413, "The image is larger than 10 MB.")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_IMAGE_BYTES:
            raise MeshpicError(413, "The image is larger than 10 MB.")
    return bytes(body)


def _hours_left(expires_at: str | None) -> float | None:
    if not expires_at:
        return None
    try:
        when = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (when - datetime.now(UTC)).total_seconds() / 3600


async def _apply_retention(short_id: str, retention_hours: int) -> tuple[bool, str | None]:
    """Set the keep time; (confirmed, new expiry). Never raises."""
    for _attempt in (0, 1):
        try:
            _s, patch_body = await _call(
                "PATCH",
                f"/_ui/my-images/{short_id}",
                json={"retention_hours": retention_hours},
            )
            answer = _json(patch_body) if patch_body else {}
        except MeshpicError as exc:
            logger.info("meshpic retention change failed: %s", exc.status)
            continue
        expiry = _iso(answer.get("expires_at")) if isinstance(answer, dict) else None
        if expiry is None:
            # No expiry in the answer: look it up in the list.
            try:
                listed = await list_uploads()
            except MeshpicError:
                listed = {"uploads": []}
            match = [u for u in listed["uploads"] if u["short_id"] == short_id]
            expiry = match[0]["expires_at"] if match else None
        left = _hours_left(expiry)
        if left is not None and abs(left - retention_hours) <= 0.25:
            return True, expiry
        logger.info("meshpic retention not confirmed")
        return False, expiry
    return False, None


async def upload_image(data: bytes, content_type: str, retention_hours: int) -> dict[str, Any]:
    ext = ALLOWED_TYPES[content_type]
    _check_rate()
    _session.upload_times.append(time.monotonic())
    _status, body = await asyncio.wait_for(
        _call(
            "POST",
            "/upload",
            upload=True,
            # Never the original file name: it can say where or who.
            files={"file": (f"image.{ext}", data, content_type)},
        ),
        UPLOAD_DEADLINE_SECONDS,
    )
    result = _json(body)
    if not isinstance(result, dict):
        raise MeshpicError(502, "meshpic.org sent an answer Othex does not understand.")
    short_id = result.get("short_id")
    if not isinstance(short_id, str) or not SHORT_ID_RE.match(short_id):
        raise MeshpicError(502, "meshpic.org sent an answer Othex does not understand.")
    expires_at = _iso(result.get("expires_at"))
    logger.info("meshpic upload done: %d bytes, %s", len(data), content_type)

    # From here on the image is on meshpic: nothing below may fail the upload.
    applied = True
    left = _hours_left(expires_at)
    if left is None or abs(left - retention_hours) > 0.25:
        try:
            applied, new_expiry = await asyncio.wait_for(
                _apply_retention(short_id, retention_hours), RETENTION_DEADLINE_SECONDS
            )
        except Exception as exc:  # noqa: BLE001 - the upload itself worked
            logger.info("meshpic retention change failed: %s", exc.__class__.__name__)
            applied, new_expiry = False, None
        expires_at = new_expiry or expires_at
    return {
        "short_id": short_id,
        "link": link_for(short_id),
        "expires_at": expires_at,
        "retention_hours": retention_hours,
        "retention_applied": applied,
        "bytes": len(data),
    }


async def list_uploads() -> dict[str, Any]:
    if not _current_cookie():
        return {"uploads": [], "truncated": False, "retention_options": list(RETENTION_HOURS)}
    _status, body = await _call("GET", "/_ui/my-images", ok=(200,))
    data = _json(body)
    images = data.get("images") if isinstance(data, dict) else None
    uploads = []
    for item in images if isinstance(images, list) else []:
        if not isinstance(item, dict):
            continue
        short_id = item.get("short_id")
        if not isinstance(short_id, str) or not SHORT_ID_RE.match(short_id):
            continue
        uploads.append(
            {
                "short_id": short_id,
                "link": link_for(short_id),
                "expires_at": _iso(item.get("expires_at")),
                "retention_hours": _int(item.get("retention_hours")),
                "image_count": _int(item.get("image_count")) or 1,
                "view_count": _int(item.get("view_count")),
            }
        )
    truncated = len(uploads) > MAX_LISTED
    uploads.sort(key=lambda u: u["expires_at"] or "", reverse=True)
    return {
        "uploads": uploads[:MAX_LISTED],
        "truncated": truncated,
        "retention_options": list(RETENTION_HOURS),
    }


async def delete_upload(short_id: str) -> dict[str, Any]:
    if not _current_cookie():
        raise MeshpicError(404, "This upload is not in this app's list.")
    try:
        await _call("DELETE", f"/_ui/my-images/{short_id}", ok=(200, 204))
    except MeshpicError as exc:
        if exc.status == 404:
            # Expired, or not owned by this session: meshpic does not say which.
            return {"deleted": False, "gone": True}
        raise
    logger.info("meshpic upload deleted")
    return {"deleted": True, "gone": False}


# --------------------------------------------------------------------------- routes


def _raise(exc: MeshpicError) -> NoReturn:
    raise HTTPException(status_code=exc.status, detail=exc.detail)


async def _locked(
    coro_factory: Callable[[], Awaitable[dict[str, Any]]], deadline: float
) -> dict[str, Any]:
    async def run() -> dict[str, Any]:
        async with _session.lock:
            return await coro_factory()

    try:
        # The deadline covers waiting for the lock too.
        return await asyncio.wait_for(run(), deadline)
    except TimeoutError:
        raise HTTPException(
            status_code=504, detail="meshpic.org did not answer in time. Try again."
        ) from None
    except MeshpicError as exc:
        _raise(exc)


@router.post("/upload")
async def meshpic_upload(
    request: Request,
    retention_hours: int = Query(DEFAULT_RETENTION_HOURS),
) -> dict:
    if retention_hours not in RETENTION_HOURS:
        raise HTTPException(status_code=422, detail="Keep time must be 1, 6, 24, 72 or 168 hours.")
    declared = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if declared not in ALLOWED_TYPES:
        raise HTTPException(
            status_code=415, detail="Only JPG, PNG, GIF and WebP images can be uploaded."
        )
    try:
        _check_rate()
    except MeshpicError as exc:
        _raise(exc)
    # Turn extra uploads away before reading them, so waiting bodies stay few.
    if _session.uploads_waiting >= MAX_UPLOADS_WAITING:
        raise HTTPException(
            status_code=429, detail="Another upload is still running. Try again in a moment."
        )
    _session.uploads_waiting += 1
    try:
        try:
            data = await asyncio.wait_for(_read_body(request), BODY_DEADLINE_SECONDS)
        except TimeoutError:
            raise HTTPException(
                status_code=408, detail="The image took too long to arrive."
            ) from None
        except MeshpicError as exc:
            _raise(exc)
        if not data:
            raise HTTPException(status_code=400, detail="The image is empty.")
        sniffed = sniff_type(data)
        if sniffed is None or sniffed != declared:
            raise HTTPException(
                status_code=415, detail="Only JPG, PNG, GIF and WebP images can be uploaded."
            )
        if has_metadata(data, sniffed):
            raise HTTPException(
                status_code=415,
                detail="The image still has hidden details (like location). Send it with the "
                "app's image button, which removes them.",
            )

        async def forward() -> dict[str, Any]:
            # Cancelled in the browser while waiting: do not upload it.
            if await request.is_disconnected():
                raise MeshpicError(499, "The upload was cancelled.")
            return await upload_image(data, sniffed, retention_hours)

        return await _locked(forward, UPLOAD_DEADLINE_SECONDS + RETENTION_DEADLINE_SECONDS + 5)
    finally:
        _session.uploads_waiting -= 1


@router.get("/uploads")
async def meshpic_uploads() -> dict:
    return await _locked(list_uploads, CALL_DEADLINE_SECONDS)


@router.delete("/uploads/{short_id}")
async def meshpic_delete(short_id: str) -> dict:
    if not SHORT_ID_RE.match(short_id):
        raise HTTPException(status_code=422, detail="Not a meshpic link id.")
    return await _locked(lambda: delete_upload(short_id), CALL_DEADLINE_SECONDS)
