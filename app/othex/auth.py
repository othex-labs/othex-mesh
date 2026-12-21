"""Othex: password login with a hashed password and a signed session cookie.

Replaces the core app's HTTP basic auth when MESHCORE_OTHEX_PASSWORD_FILE is set:

  * the password is stored as ``scrypt$n$r$p$salt$hash`` (base64 salt/hash) in
    that file, written by ``python -m app.othex.auth set-password``;
  * a random session key lives next to it (``<file>.session-key``, mode 600);
  * a pure ASGI middleware checks an HMAC-signed session cookie on every HTTP
    request and websocket handshake, except a short list of public paths
    (login page, manifest, icons, service worker, robots.txt, CA download);
  * open websockets are re-checked on every message and closed (code 4401)
    once the session expires, is logged out, or the password or session key
    changes; logout revokes the session id on the server
    (``<file>.revoked``, re-read when it changes and merged on write; the
    service is meant to run as one process);
  * requests from another origin (Origin or Sec-Fetch-Site) are refused,
    so another site or service on the same host cannot use the cookie;
  * every login attempt is counted before the password check, and at most
    SCRYPT_CONCURRENCY checks run at once;
  * the CA download serves parsed X.509 certificates only, never key material.

When the setting is empty nothing here is installed except the CA download
route, so core behavior (basic auth if configured, else open) is kept.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
import getpass
import hashlib
import hmac
import html
import json
import logging
import os
import re
import secrets
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding
from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.datastructures import Headers
from starlette.middleware.cors import CORSMiddleware

logger = logging.getLogger(__name__)

# Othex: kept name: renaming the cookie would sign everyone out (CONTRIBUTING.md, "Names that stay").
COOKIE_NAME = "othex_session"
SESSION_TTL_SECONDS = 30 * 24 * 3600
MIN_PASSWORD_LENGTH = 8

LOGIN_PAGE_PATH = "/othex/login"
LOGIN_API_PATH = "/api/othex/login"
LOGOUT_API_PATH = "/api/othex/logout"
SESSION_API_PATH = "/api/othex/session"
CA_CERT_PATH = "/othex/ca.crt"

# Exact paths reachable without a session. Nothing else is public.
EXEMPT_PATHS = frozenset(
    {
        LOGIN_PAGE_PATH,
        LOGIN_API_PATH,
        CA_CERT_PATH,
        "/site.webmanifest",
        "/sw.js",
        "/favicon.ico",
        "/favicon.svg",
        "/favicon-96x96.png",
        "/favicon-256x256.png",
        "/apple-touch-icon.png",
        "/web-app-manifest-192x192.png",
        "/web-app-manifest-512x512.png",
        "/othex-maskable-192.png",
        "/othex-maskable-512.png",
        "/robots.txt",
    }
)

RATE_LIMIT_FAILURES = 5
RATE_LIMIT_WINDOW_SECONDS = 5 * 60

# Bounds unauthenticated work: a login body is tiny, and each scrypt check
# takes about 16 MiB, so only a couple run at a time.
MAX_LOGIN_BODY_BYTES = 8192
SCRYPT_CONCURRENCY = 2

# Websocket close code when the session behind an open socket ends.
WS_SESSION_ENDED_CODE = 4401

MAX_CA_FILE_BYTES = 64 * 1024

LOGIN_REQUIRED_DETAIL = "Login required"
_UNAUTHORIZED_BODY = json.dumps({"detail": LOGIN_REQUIRED_DETAIL}).encode("utf-8")
CROSS_ORIGIN_DETAIL = "Cross-site request refused"
_CROSS_ORIGIN_BODY = json.dumps({"detail": CROSS_ORIGIN_DETAIL}).encode("utf-8")

# scrypt defaults: 16 MiB of memory per hash, about 50 ms on a desktop CPU.
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1


# ── Password hashing ──────────────────────────────────────────────────────


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _wall() -> float:
    """Wall clock for session times (tests replace it)."""
    return time.time()


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int, dklen: int) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        maxmem=max(64 * 1024 * 1024, 256 * n * r * p),
        dklen=dklen,
    )


def hash_password(password: str, *, n: int = SCRYPT_N, r: int = SCRYPT_R, p: int = SCRYPT_P) -> str:
    salt = secrets.token_bytes(16)
    digest = _scrypt(password, salt, n, r, p, 32)
    return f"scrypt${n}${r}${p}${_b64e(salt)}${_b64e(digest)}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, n_s, r_s, p_s, salt_s, hash_s = encoded.strip().split("$")
        if scheme != "scrypt":
            return False
        n, r, p = int(n_s), int(r_s), int(p_s)
        if n < 2 or n > 2**20 or n & (n - 1) or not 1 <= r <= 32 or not 1 <= p <= 16:
            return False
        salt, expected = _b64d(salt_s), _b64d(hash_s)
        if not salt or not expected:
            return False
        actual = _scrypt(password, salt, n, r, p, len(expected))
    except (ValueError, TypeError, MemoryError):
        return False
    return hmac.compare_digest(actual, expected)


# ── Files ─────────────────────────────────────────────────────────────────


def _write_private(path: Path, text: str) -> None:
    """Write a file atomically with mode 600."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    # O_BINARY: on Windows, no second newline translation under the text layer
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def session_key_path(password_file: Path) -> Path:
    return password_file.with_name(password_file.name + ".session-key")


def revoked_path(password_file: Path) -> Path:
    return password_file.with_name(password_file.name + ".revoked")


def _file_stamp(path: Path) -> tuple[int, int, int] | None:
    """Changes whenever the file is rewritten (atomic replace gives a new inode)."""
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


class CredentialsChanged(RuntimeError):
    """The password changed between checking it and issuing a session."""


class RevocationNotSaved(OSError):
    """A logout could not be written to the revoked-session file."""


class AuthStore:
    """Password hash + session key, re-read when the hash file changes."""

    def __init__(self, password_file: str | os.PathLike[str]) -> None:
        self.password_file = Path(password_file).expanduser()
        self.key_file = session_key_path(self.password_file)
        self.revoked_file = revoked_path(self.password_file)
        self._hash_cache: tuple[tuple[int, int, int], str] | None = None
        self._secret: bytes | None = None
        self._secret_stamp: tuple[int, int, int] | None = None
        self._revoked: dict[str, int] | None = None
        self._revoked_stamp: tuple[int, int, int] | None = None
        # Revocations this process could not save yet; kept and retried.
        self._unsaved: dict[str, int] = {}
        self._revoke_lock = threading.RLock()

    def password_hash(self) -> str | None:
        stamp = _file_stamp(self.password_file)
        if stamp is None:
            self._hash_cache = None
            return None
        if self._hash_cache is None or self._hash_cache[0] != stamp:
            try:
                text = self.password_file.read_text(encoding="utf-8").strip()
            except OSError:
                return None
            self._hash_cache = (stamp, text)
        return self._hash_cache[1] or None

    def secret(self) -> bytes:
        """Session key; re-read when the key file changes (rotating it signs everyone out)."""
        stamp = _file_stamp(self.key_file)
        if self._secret is None or stamp is None or stamp != self._secret_stamp:
            self._secret = self._load_or_create_secret()
            self._secret_stamp = _file_stamp(self.key_file)
        return self._secret

    def _load_or_create_secret(self) -> bytes:
        try:
            text = self.key_file.read_text(encoding="utf-8").strip()
            if len(text) >= 64:
                return bytes.fromhex(text)
            logger.warning("Othex session key file %s is too short; replacing it", self.key_file)
        except FileNotFoundError:
            pass
        except ValueError:
            logger.warning("Othex session key file %s is unreadable; replacing it", self.key_file)
        _write_private(self.key_file, secrets.token_hex(32) + "\n")
        logger.info("Created Othex session key at %s", self.key_file)
        return bytes.fromhex(self.key_file.read_text(encoding="utf-8").strip())

    def _signing_key(self, pw_hash: str | None = None) -> bytes | None:
        pw_hash = pw_hash or self.password_hash()
        if not pw_hash:
            return None
        # Bound to the hash, so setting a new password signs everyone out.
        return hmac.new(self.secret(), b"othex-session\0" + pw_hash.encode(), "sha256").digest()

    def verified_hash(self, password: str) -> str | None:
        """The password hash this password matched, or None.

        Pass it to issue_session(), so a password change during the slow
        check cannot hand out a session for the new password.
        """
        pw_hash = self.password_hash()
        if pw_hash and verify_password(password, pw_hash):
            return pw_hash
        return None

    def check_password(self, password: str) -> bool:
        return self.verified_hash(password) is not None

    def issue_session(self, now: float | None = None, *, pw_hash: str | None = None) -> str:
        """Sign a new session. With pw_hash, refuse if the password changed since."""
        if pw_hash is not None and pw_hash != self.password_hash():
            raise CredentialsChanged("The password changed during login")
        key = self._signing_key(pw_hash)
        if key is None:
            raise RuntimeError("No password is set")
        issued = int(now if now is not None else _wall())
        payload = f"v1.{issued}.{_b64e(secrets.token_bytes(12))}"
        sig = _b64e(hmac.new(key, payload.encode(), "sha256").digest())
        return f"{payload}.{sig}"

    def _session(self, value: str | None, now: float | None = None) -> tuple[int, str] | None:
        """(issued, session id) for a valid, unrevoked session cookie, else None."""
        if not value:
            return None
        key = self._signing_key()
        if key is None:
            return None
        payload, _, sig = value.rpartition(".")
        parts = payload.split(".")
        if len(parts) != 3 or parts[0] != "v1":
            return None
        expected = _b64e(hmac.new(key, payload.encode(), "sha256").digest())
        if not hmac.compare_digest(sig.encode(), expected.encode()):
            return None
        try:
            issued = int(parts[1])
        except ValueError:
            return None
        now = now if now is not None else _wall()
        if not issued - 60 <= now < issued + SESSION_TTL_SECONDS:
            return None
        if parts[2] in self._revoked_ids():
            return None
        return issued, parts[2]

    def session_valid(self, value: str | None, now: float | None = None) -> bool:
        return self._session(value, now) is not None

    def _read_revoked_file(self) -> dict[str, int]:
        try:
            data = json.loads(self.revoked_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            logger.warning("Othex revoked-session file %s is unreadable", self.revoked_file)
            return {}
        if not isinstance(data, dict):
            logger.warning("Othex revoked-session file %s is unreadable", self.revoked_file)
            return {}
        revoked: dict[str, int] = {}
        for sid, until in data.items():
            if isinstance(until, int) and not isinstance(until, bool):
                revoked[str(sid)] = until
        return revoked

    def _revoked_ids(self) -> dict[str, int]:
        """Revoked session ids; re-read whenever the file changes on disk."""
        stamp = _file_stamp(self.revoked_file)
        if self._revoked is None or stamp != self._revoked_stamp:
            with self._revoke_lock:
                revoked = self._read_revoked_file()
                revoked.update(self._unsaved)
                self._revoked = revoked
                self._revoked_stamp = stamp
        return self._revoked

    def revoke_session(self, value: str | None, now: float | None = None) -> bool:
        """Log one session out on the server. Returns False if it was not valid.

        Reads the latest file, adds this session and replaces the file
        atomically, so no other revocation is lost. Raises RevocationNotSaved
        if the file cannot be written; the session is still refused by this
        process, and the save is retried on the next logout.
        """
        now = now if now is not None else _wall()
        session = self._session(value, now)
        if session is None:
            return False
        issued, session_id = session
        with self._revoke_lock:
            revoked = self._read_revoked_file()
            revoked.update(self._unsaved)
            revoked[session_id] = issued + SESSION_TTL_SECONDS
            for sid, until in list(revoked.items()):
                if until <= now:
                    del revoked[sid]
            if len(revoked) > 10_000:
                for sid in sorted(revoked, key=revoked.__getitem__)[: len(revoked) - 10_000]:
                    del revoked[sid]
            self._revoked = revoked
            try:
                _write_private(self.revoked_file, json.dumps(revoked) + "\n")
            except OSError as exc:
                self._unsaved[session_id] = revoked[session_id]
                raise RevocationNotSaved(str(exc)) from exc
            self._unsaved.clear()
            self._revoked_stamp = _file_stamp(self.revoked_file)
        return True


# ── Rate limit ────────────────────────────────────────────────────────────


class LoginLimiter:
    """At most RATE_LIMIT_FAILURES failed logins per IP per window."""

    def __init__(
        self, limit: int = RATE_LIMIT_FAILURES, window: float = RATE_LIMIT_WINDOW_SECONDS
    ) -> None:
        self.limit = limit
        self.window = window
        self._failures: dict[str, deque[float]] = {}

    def _recent(self, ip: str, now: float) -> deque[float]:
        q = self._failures.get(ip)
        if q is None:
            return deque()
        while q and q[0] <= now - self.window:
            q.popleft()
        if not q:
            self._failures.pop(ip, None)
        return q

    def retry_after(self, ip: str, now: float | None = None) -> int:
        """Seconds until this IP may try again; 0 when allowed."""
        now = now if now is not None else time.monotonic()
        q = self._recent(ip, now)
        if len(q) < self.limit:
            return 0
        return max(1, int(q[0] + self.window - now + 0.999))

    def reserve(self, ip: str, now: float | None = None) -> int:
        """Count an attempt as a failure before the password is checked.

        Check and record happen with no await in between, so concurrent
        requests cannot all slip under the limit. Returns 0 when the attempt
        may go ahead (call reset() if it succeeds), else seconds to wait.
        """
        now = now if now is not None else time.monotonic()
        wait = self.retry_after(ip, now)
        if wait:
            return wait
        self.record_failure(ip, now)
        return 0

    def record_failure(self, ip: str, now: float | None = None) -> None:
        now = now if now is not None else time.monotonic()
        if len(self._failures) > 10_000:
            for key in list(self._failures):
                self._recent(key, now)
        self._failures.setdefault(ip, deque()).append(now)

    def reset(self, ip: str) -> None:
        self._failures.pop(ip, None)


# ── Middleware ────────────────────────────────────────────────────────────


def _cookie_from_headers(headers: Headers) -> str | None:
    for raw in headers.getlist("cookie"):
        for part in raw.split(";"):
            name, sep, value = part.strip().partition("=")
            if sep and name == COOKIE_NAME:
                return value.strip().strip('"')
    return None


def _safe_next(target: str | None) -> str:
    """Only allow same-site relative paths as a post-login target."""
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return "/"
    if target.startswith(LOGIN_PAGE_PATH):
        return "/"
    return target


_DEFAULT_PORTS = {"http": 80, "https": 443}
_WS_SCHEMES = {"ws": "http", "wss": "https"}


def _origin_matches_host(origin: str, scope, headers: Headers) -> bool:
    """True when Origin is this server's own scheme, host and port (Host header)."""
    try:
        o = urlsplit(origin)
        o_port = o.port
        h = urlsplit("//" + headers.get("host", ""))
        h_port = h.port
    except ValueError:
        return False
    o_scheme = o.scheme.lower()
    if o_scheme not in _DEFAULT_PORTS or not o.hostname or not h.hostname:
        return False
    scheme = scope.get("scheme", "http")
    scheme = _WS_SCHEMES.get(scheme, scheme)
    # A TLS proxy in front may hand us plain http, never the other way round.
    if o_scheme != scheme and not (scheme == "http" and o_scheme == "https"):
        return False
    default = _DEFAULT_PORTS[o_scheme]
    return o.hostname == h.hostname and (o_port or default) == (h_port or default)


def is_cross_origin(scope, headers: Headers) -> bool:
    """A browser request started by another origin (another site, or another
    port on this host). Requests without these headers (curl, scripts) pass.
    Top-level GET navigations are allowed: they cannot read the answer, and
    the strict cookie is not sent cross-site anyway."""
    origin = headers.get("origin")
    if origin is not None and not _origin_matches_host(origin, scope, headers):
        return True
    if headers.get("sec-fetch-site", "").lower() in {"cross-site", "same-site"}:
        navigation = (
            scope["type"] == "http"
            and scope.get("method") in {"GET", "HEAD"}
            and headers.get("sec-fetch-mode", "").lower() == "navigate"
        )
        return not navigation
    return False


class OthexAuthMiddleware:
    """Require a valid session cookie on every HTTP request and websocket."""

    def __init__(self, app, *, store: AuthStore) -> None:
        self.app = app
        self.store = store

    async def __call__(self, scope, receive, send) -> None:
        scope_type = scope["type"]
        if scope_type not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        root = scope.get("root_path", "") or ""
        if root and path.startswith(root):
            path = path[len(root) :] or "/"
        if path in EXEMPT_PATHS and path != LOGIN_API_PATH:
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        # Checked before the cookie and before a login attempt is counted.
        if is_cross_origin(scope, headers):
            logger.warning("Othex refused a cross-site request to %s", path)
            if scope_type == "websocket":
                await self._deny_websocket(scope, send, 403, _CROSS_ORIGIN_BODY)
            else:
                await _send_json(send, 403, _CROSS_ORIGIN_BODY)
            return
        if path == LOGIN_API_PATH:
            await self.app(scope, receive, send)
            return

        cookie = _cookie_from_headers(headers)
        if self.store.session_valid(cookie):
            if scope_type == "websocket":
                receive, send = self._guard_websocket(cookie, receive, send)
            await self.app(scope, receive, send)
            return

        if scope_type == "websocket":
            await self._deny_websocket(scope, send)
            return

        method = scope.get("method", "GET")
        wants_html = "text/html" in headers.get("accept", "")
        if method in {"GET", "HEAD"} and wants_html and not path.startswith("/api/"):
            target = path
            if scope.get("query_string"):
                target += "?" + scope["query_string"].decode("latin-1")
            location = f"{root}{LOGIN_PAGE_PATH}?next={quote(_safe_next(target), safe='')}"
            await send(
                {
                    "type": "http.response.start",
                    "status": 303,
                    "headers": [
                        (b"location", location.encode("latin-1")),
                        (b"cache-control", b"no-store"),
                        (b"content-length", b"0"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": b""})
            return

        await _send_json(send, 401, _UNAUTHORIZED_BODY)

    def _guard_websocket(self, cookie: str | None, receive, send):
        """Wrap an accepted socket so it closes once its session ends.

        The session is re-checked before every message the server sends and
        after every message the client sends (the app pings every 30 s), so
        expiry, logout, a new password or a new session key close the socket
        with WS_SESSION_ENDED_CODE.
        """
        store = self.store
        closed = False

        async def close_ended() -> None:
            nonlocal closed
            if closed:
                return
            closed = True
            logger.info("Othex: closing a websocket whose session ended")
            try:
                await send(
                    {
                        "type": "websocket.close",
                        "code": WS_SESSION_ENDED_CODE,
                        "reason": "session ended",
                    }
                )
            except Exception:  # noqa: BLE001 - the peer may already be gone
                pass

        async def guarded_receive():
            if closed:
                return {"type": "websocket.disconnect", "code": WS_SESSION_ENDED_CODE}
            message = await receive()
            if message["type"] == "websocket.receive" and not store.session_valid(cookie):
                await close_ended()
                return {"type": "websocket.disconnect", "code": WS_SESSION_ENDED_CODE}
            return message

        async def guarded_send(message) -> None:
            kind = message["type"]
            if kind == "websocket.send" and (closed or not store.session_valid(cookie)):
                await close_ended()
                # Starlette turns OSError into WebSocketDisconnect for the app.
                raise OSError("Othex session ended")
            if kind == "websocket.close" and closed:
                return
            await send(message)

        return guarded_receive, guarded_send

    @staticmethod
    async def _deny_websocket(scope, send, status: int = 401, body: bytes = _UNAUTHORIZED_BODY):
        if "websocket.http.response" in scope.get("extensions", {}):
            await _send_json(send, status, body, prefix="websocket.http.response")
        else:
            await send({"type": "websocket.close", "code": 1008})


async def _send_json(send, status: int, body: bytes, prefix: str = "http.response") -> None:
    await send(
        {
            "type": f"{prefix}.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"cache-control", b"no-store"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": f"{prefix}.body", "body": body})


# ── Login page ────────────────────────────────────────────────────────────

_LOGIN_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover, interactive-widget=resizes-content">
<meta name="theme-color" content="#0c0c0e">
<meta name="robots" content="noindex">
<title>Sign in - Othex Mesh</title>
<link rel="icon" type="image/svg+xml" href="{root}/favicon.svg">
<link rel="icon" type="image/png" href="{root}/favicon-96x96.png" sizes="96x96">
<link rel="apple-touch-icon" href="{root}/apple-touch-icon.png">
<link rel="manifest" href="{root}/site.webmanifest" crossorigin="use-credentials">
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; font-weight: 400; }}
  html, body {{ min-height: 100%; background: #0c0c0e; }}
  body {{
    color: #96969c;
    font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    font-size: 16px; line-height: 1.5;
    display: flex; align-items: center; justify-content: center;
    min-height: 100dvh;
    padding: max(24px, env(safe-area-inset-top)) 20px max(24px, env(safe-area-inset-bottom));
  }}
  main {{ width: 100%; max-width: 360px; }}
  h1 {{ font-size: 1.5rem; font-weight: 500; color: #96969c; margin-bottom: 4px; }}
  .sub {{ color: #85858c; margin-bottom: 28px; }}
  label {{ display: block; color: #85858c; margin-bottom: 8px; }}
  .glyph {{ display: block; width: 48px; height: 48px; margin-bottom: 16px; fill: #8ccbd3; }}
  .field {{ position: relative; }}
  input {{
    width: 100%; min-height: 48px; padding: 10px 56px 10px 14px;
    background: #16161a; color: #96969c; font: inherit;
    border: 0; border-radius: 10px;
  }}
  input:focus {{ outline: 2px solid #8ccbd3; outline-offset: 1px; }}
  .eye {{
    position: absolute; top: 2px; right: 2px; width: 44px; height: 44px;
    display: flex; align-items: center; justify-content: center;
    background: transparent; color: #85858c; border: 0; border-radius: 8px; cursor: pointer;
  }}
  .eye:hover {{ color: #96969c; }}
  .eye:focus-visible {{ outline: 2px solid #8ccbd3; outline-offset: 0; }}
  .eye svg {{ width: 22px; height: 22px; fill: none; stroke: currentColor; stroke-width: 1.75;
    stroke-linecap: round; stroke-linejoin: round; }}
  .caps {{ margin-top: 8px; color: #85858c; font-size: 0.9rem; }}
  .primary {{
    width: 100%; min-height: 48px; margin-top: 16px;
    background: #173b41; color: #8ccbd3; font: inherit; font-weight: 500;
    border: 0; border-radius: 10px; cursor: pointer;
  }}
  .primary:hover {{ background: #1c4850; }}
  .primary:focus-visible {{ outline: 2px solid #8ccbd3; outline-offset: 2px; }}
  .msg {{ margin-top: 16px; color: #c9a3a3; min-height: 1.5em; }}
  .help {{ margin-top: 36px; color: #85858c; font-size: 0.9rem; }}
  .help a {{ color: #8ccbd3; display: inline-block; padding: 12px 0; }}
  .fp {{ display: block; margin-top: 4px; font-family: ui-monospace, SFMono-Regular, Menlo,
    Consolas, monospace; font-size: 0.8rem; overflow-wrap: anywhere; }}
</style>
</head>
<body>
<main>
  <svg class="glyph" viewBox="0 0 512 512" aria-hidden="true" focusable="false">
    <path d="m455.68 85.902c-31.289 0-56.32 25.031-56.32 56.32 0 11.379 3.4141 21.617 8.5352 30.152l-106.38 135.39c12.516 6.2578 23.895 15.359 32.996 25.602l107.52-136.54c4.5508 1.1367 9.1016 1.707 13.652 1.707 31.289 0 56.32-25.031 56.32-56.32 0-30.719-25.031-56.32-56.32-56.32z"/>
    <path d="m256 343.04c-5.6875 0-10.809 0.57031-15.93 2.2773l-106.38-135.96c-9.1016 10.809-20.48 19.344-32.996 25.602l106.38 135.96c-5.1211 8.5352-7.3945 18.203-7.3945 28.445 0 31.289 25.031 56.32 56.32 56.32s56.32-25.031 56.32-56.32c0-31.293-25.031-56.324-56.32-56.324z"/>
    <path d="m356.69 114.91c3.9805-13.652 10.238-26.738 19.344-37.547-38.113-13.652-78.508-21.047-120.04-21.047-59.164 0-115.48 14.789-166.12 42.668-9.1016-6.8281-21.051-10.809-33.562-10.809-31.289-0.57031-56.32 25.027-56.32 55.75 0 31.289 25.031 56.32 56.32 56.32 31.289 0 56.32-25.031 56.32-56.32 0-3.4141-0.57031-6.8281-1.1367-9.6719 44.371-23.895 93.297-36.41 144.5-36.41 34.703 0 68.836 5.6914 100.69 17.066z"/>
  </svg>
  <h1>Othex Mesh</h1>
  <p class="sub">Sign in to continue.</p>
  <form method="post" action="{root}/api/othex/login">
    <input type="hidden" name="next" value="{next}">
    <label for="password">Password</label>
    <div class="field">
      <input id="password" name="password" type="password" autocomplete="current-password"
        required autofocus aria-describedby="caps">
      <button type="button" class="eye" id="eye" aria-label="Show password" aria-pressed="false">
        <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
          <path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/>
          <circle cx="12" cy="12" r="3"/>
          <path id="eye-off" d="M3 3l18 18" style="display: none"/>
        </svg>
      </button>
    </div>
    <p class="caps" id="caps" hidden>Caps Lock is on.</p>
    <button type="submit" class="primary">Sign in</button>
    <p class="msg" role="alert">{message}</p>
  </form>
  {help}
</main>
<script>
  (function () {{
    var input = document.getElementById("password");
    var eye = document.getElementById("eye");
    var slash = document.getElementById("eye-off");
    var caps = document.getElementById("caps");
    eye.addEventListener("click", function () {{
      var show = input.type === "password";
      input.type = show ? "text" : "password";
      eye.setAttribute("aria-pressed", show ? "true" : "false");
      eye.setAttribute("aria-label", show ? "Hide password" : "Show password");
      slash.style.display = show ? "" : "none";
      input.focus();
    }});
    function checkCaps(e) {{
      if (e.getModifierState) caps.hidden = !e.getModifierState("CapsLock");
    }}
    input.addEventListener("keydown", checkCaps);
    input.addEventListener("keyup", checkCaps);
    input.addEventListener("blur", function () {{ caps.hidden = true; }});
    input.form.addEventListener("submit", function () {{ input.type = "password"; }});
  }})();
</script>
</body>
</html>
"""

_CA_HELP = (
    '<p class="help">Seeing a certificate warning? '
    '<a href="{root}/othex/ca.crt" download="othex-ca.crt">Install this certificate</a>, '
    "then reopen. Before you trust it, check that its SHA-256 fingerprint matches "
    "the one you noted on the server:{fingerprints}</p>"
)


def render_login_page(
    *,
    root: str = "",
    next_path: str = "/",
    message: str = "",
    ca: bool,
    ca_fingerprints: list[str] | tuple[str, ...] = (),
) -> str:
    fingerprints = "".join(f'<span class="fp">{html.escape(fp)}</span>' for fp in ca_fingerprints)
    return _LOGIN_HTML.format(
        root=html.escape(root),
        next=html.escape(_safe_next(next_path)),
        message=html.escape(message),
        help=_CA_HELP.format(root=html.escape(root), fingerprints=fingerprints) if ca else "",
    )


# ── Routes ────────────────────────────────────────────────────────────────


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


_PEM_CERT_RE = re.compile(
    rb"-----BEGIN CERTIFICATE-----\r?\n(.*?)-----END CERTIFICATE-----[ \t]*\r?\n?", re.S
)


def _fingerprint(der: bytes) -> str:
    return ":".join(f"{b:02X}" for b in hashlib.sha256(der).digest())


def load_ca_certificates(path: Path) -> tuple[str, list[str]] | None:
    """Return (PEM text, SHA-256 fingerprints) when the file holds only certificates.

    Anything else (a private key, other PEM blocks, stray text, DER, a huge
    file) is refused and logged, so a wrong path can never publish a key.
    """
    try:
        if not path.is_file() or path.stat().st_size > MAX_CA_FILE_BYTES:
            logger.error("Othex CA file %s is missing or too large; not serving it", path)
            return None
        raw = path.read_bytes()
    except OSError as exc:
        logger.error("Othex CA file %s is unreadable: %s", path, exc)
        return None
    if b"PRIVATE KEY" in raw:
        logger.error("Othex CA file %s contains a private key; not serving it", path)
        return None
    pems: list[str] = []
    fingerprints: list[str] = []
    for match in _PEM_CERT_RE.finditer(raw):
        try:
            der = base64.b64decode(b"".join(match.group(1).split()), validate=True)
            cert = x509.load_der_x509_certificate(der)
            der = cert.public_bytes(Encoding.DER)
        except (binascii.Error, ValueError):
            logger.error("Othex CA file %s has a malformed certificate; not serving it", path)
            return None
        pems.append(cert.public_bytes(Encoding.PEM).decode("ascii"))
        fingerprints.append(_fingerprint(der))
    if not pems or _PEM_CERT_RE.sub(b"", raw).strip():
        logger.error("Othex CA file %s holds more than PEM certificates; not serving it", path)
        return None
    return "".join(pems), fingerprints


def _ca_bundle(cfg: Any) -> tuple[str, list[str]] | None:
    raw = getattr(cfg, "othex_ca_cert_path", "") or ""
    if not raw:
        return None
    return load_ca_certificates(Path(raw))


def build_router(store: AuthStore | None, limiter: LoginLimiter, cfg: Any) -> APIRouter:
    router = APIRouter(include_in_schema=False)

    @router.get(CA_CERT_PATH)
    async def othex_ca_cert():
        bundle = _ca_bundle(cfg)
        if bundle is None:
            return JSONResponse(status_code=404, content={"detail": "No certificate configured"})
        return Response(
            bundle[0].encode("ascii"),
            media_type="application/x-x509-ca-cert",
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": 'attachment; filename="othex-ca.crt"',
            },
        )

    @router.get(SESSION_API_PATH)
    async def othex_session():
        # Lets the UI show "Sign out" only when password login is on.
        return JSONResponse({"login": store is not None}, headers={"Cache-Control": "no-store"})

    if store is None:
        return router

    def _page(request: Request, *, next_path: str, message: str = "", status: int = 200):
        if not store.password_hash() and not message:
            message = "No password is set yet. Set one on the server first."
        bundle = _ca_bundle(cfg)
        body = render_login_page(
            root=request.scope.get("root_path", "") or "",
            next_path=next_path,
            message=message,
            ca=bundle is not None,
            ca_fingerprints=bundle[1] if bundle else (),
        )
        return HTMLResponse(body, status_code=status, headers={"Cache-Control": "no-store"})

    def _set_cookie(response: Response, token: str) -> None:
        response.set_cookie(
            COOKIE_NAME,
            token,
            max_age=SESSION_TTL_SECONDS,
            path="/",
            httponly=True,
            secure=True,
            samesite="strict",
        )

    @router.get(LOGIN_PAGE_PATH)
    async def othex_login_page(request: Request, next: str = "/"):
        if store.session_valid(request.cookies.get(COOKIE_NAME)):
            root = request.scope.get("root_path", "") or ""
            return RedirectResponse(root + _safe_next(next), status_code=303)
        return _page(request, next_path=next)

    scrypt_slots = asyncio.Semaphore(SCRYPT_CONCURRENCY)

    def _too_large(request: Request, is_json: bool):
        msg = "That request is too large."
        if is_json:
            return JSONResponse(status_code=413, content={"detail": msg})
        return _page(request, next_path="/", message=msg, status=413)

    @router.post(LOGIN_API_PATH)
    async def othex_login(request: Request):
        content_type = request.headers.get("content-type", "")
        is_json = content_type.startswith("application/json")
        declared = request.headers.get("content-length")
        if declared is not None and (
            not declared.isdigit() or int(declared) > MAX_LOGIN_BODY_BYTES
        ):
            return _too_large(request, is_json)
        raw = bytearray()
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > MAX_LOGIN_BODY_BYTES:
                return _too_large(request, is_json)
        password, next_path = "", "/"
        if is_json:
            try:
                data = json.loads(bytes(raw) or b"{}")
            except ValueError:
                data = {}
            if isinstance(data, dict):
                password = str(data.get("password") or "")
                next_path = str(data.get("next") or "/")
        else:
            form = parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True)
            password = (form.get("password") or [""])[0]
            next_path = (form.get("next") or ["/"])[0]

        ip = _client_ip(request)
        # Counted as a failure up front; cleared below when the password is right.
        wait = limiter.reserve(ip)
        if wait:
            msg = "Too many tries. Please wait a few minutes and try again."
            if is_json:
                return JSONResponse(
                    status_code=429, content={"detail": msg}, headers={"Retry-After": str(wait)}
                )
            resp = _page(request, next_path=next_path, message=msg, status=429)
            resp.headers["Retry-After"] = str(wait)
            return resp

        verified: str | None = None
        if password:
            async with scrypt_slots:
                verified = await asyncio.to_thread(store.verified_hash, password)
        token: str | None = None
        if verified is not None:
            try:
                token = store.issue_session(pw_hash=verified)
            except CredentialsChanged:
                logger.warning("Othex login from %s raced a password change; refused", ip)
        if token is None:
            logger.warning("Othex login failed from %s", ip)
            msg = "That password did not work. Check it and try again."
            if is_json:
                return JSONResponse(status_code=401, content={"detail": msg})
            return _page(request, next_path=next_path, message=msg, status=401)

        limiter.reset(ip)
        root = request.scope.get("root_path", "") or ""
        response: Response
        if is_json:
            response = JSONResponse({"ok": True, "next": _safe_next(next_path)})
        else:
            response = RedirectResponse(root + _safe_next(next_path), status_code=303)
        response.headers["Cache-Control"] = "no-store"
        _set_cookie(response, token)
        return response

    @router.post(LOGOUT_API_PATH)
    async def othex_logout(request: Request):
        root = request.scope.get("root_path", "") or ""
        if "application/json" in request.headers.get("accept", ""):
            response: Response = JSONResponse({"ok": True})
        else:
            response = RedirectResponse(root + LOGIN_PAGE_PATH, status_code=303)
        try:
            store.revoke_session(request.cookies.get(COOKIE_NAME))
        except RevocationNotSaved as exc:
            logger.error("Could not save an Othex sign-out to %s: %s", store.revoked_file, exc)
            response = JSONResponse(
                status_code=500,
                content={"detail": "Signed out here, but the server could not save it."},
            )
        response.delete_cookie(COOKIE_NAME, path="/", secure=True, httponly=True, samesite="strict")
        return response

    return router


# ── Install ───────────────────────────────────────────────────────────────


def _drop_cors_credentials(app: FastAPI) -> None:
    """The core app allows any origin with credentials; with a login cookie, no origin may."""
    for m in app.user_middleware:
        if m.cls is CORSMiddleware and m.kwargs.get("allow_credentials"):
            m.kwargs["allow_credentials"] = False
            logger.info("Othex password login turns off credentialed CORS")


def install(app: FastAPI, cfg: Any = None) -> AuthStore | None:
    """Wire login into the app. Call it after all other middleware is added.

    The auth middleware is inserted outermost, and core basic auth is
    dropped, so a browser never sees both a basic-auth prompt and the login
    page. Without MESHCORE_OTHEX_PASSWORD_FILE only the CA route is added.
    """
    if cfg is None:
        from app.config import settings as cfg

    store: AuthStore | None = None
    password_file = getattr(cfg, "othex_password_file", "") or ""
    if password_file:
        from app.security import BasicAuthMiddleware

        store = AuthStore(password_file)
        before = len(app.user_middleware)
        app.user_middleware[:] = [
            m for m in app.user_middleware if m.cls is not BasicAuthMiddleware
        ]
        if len(app.user_middleware) != before:
            logger.info("Othex password login replaces HTTP basic auth")
        if not store.password_hash():
            logger.error(
                "MESHCORE_OTHEX_PASSWORD_FILE=%s has no password; every request is refused "
                "until one is set with: python -m app.othex.auth set-password",
                password_file,
            )
        store.secret()  # create the session key now, not on the first request
        _drop_cors_credentials(app)
        app.add_middleware(OthexAuthMiddleware, store=store)

    bundle = _ca_bundle(cfg)
    if bundle is not None:
        logger.info("Othex CA download SHA-256 fingerprint: %s", ", ".join(bundle[1]))
    app.include_router(build_router(store, LoginLimiter(), cfg))
    return store


# ── CLI ───────────────────────────────────────────────────────────────────


def _read_new_password() -> str:
    if not sys.stdin.isatty():
        line = sys.stdin.readline()
        return line.rstrip("\r\n")
    first = getpass.getpass("New password: ")
    second = getpass.getpass("Repeat it: ")
    if first != second:
        raise SystemExit("The two passwords do not match. Nothing was changed.")
    return first


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.othex.auth")
    sub = parser.add_subparsers(dest="command", required=True)
    sp = sub.add_parser("set-password", help="set the login password (reads stdin or prompts)")
    sp.add_argument("--file", help="hash file (default: MESHCORE_OTHEX_PASSWORD_FILE)")
    args = parser.parse_args(argv)

    if args.command == "set-password":
        target = args.file or os.environ.get("MESHCORE_OTHEX_PASSWORD_FILE", "")
        if not target:
            parser.error("set MESHCORE_OTHEX_PASSWORD_FILE or pass --file")
        password = _read_new_password()
        if len(password) < MIN_PASSWORD_LENGTH:
            raise SystemExit(f"Use at least {MIN_PASSWORD_LENGTH} characters. Nothing was changed.")
        path = Path(target).expanduser()
        _write_private(path, hash_password(password) + "\n")
        AuthStore(path).secret()
        print(f"Password hash written to {path} (mode 600). Existing sessions are signed out.")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
