"""Othex password login: hashing, session cookie, middleware, rate limit, CLI."""

from __future__ import annotations

import asyncio
import base64
import datetime
import hashlib
import io
import json
import os
import stat
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse

from app.othex import auth, pwa
from app.security import BasicAuthMiddleware, add_optional_basic_auth_middleware

PASSWORD = "correct horse battery"

# Windows has no Unix permission bits; the mode checks run everywhere else.
UNIX_MODES = os.name != "nt"


def _make_cert_der(name: str = "Othex Test CA") -> bytes:
    """A throwaway self-signed CA certificate (the key is never stored)."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    start = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start)
        .not_valid_after(start + datetime.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.DER)


CERT_DER = _make_cert_der()
# A DER SEQUENCE that is not a certificate.
NOT_A_CERT_DER = b"0\x03\x02\x01\x01"


def _pem(der: bytes, label: str = "CERTIFICATE") -> str:
    body = base64.b64encode(der).decode()
    return f"-----BEGIN {label}-----\n{body}\n-----END {label}-----\n"


def _fp(der: bytes) -> str:
    return ":".join(f"{b:02X}" for b in hashlib.sha256(der).digest())


def _cfg(tmp_path, *, password: str | None = PASSWORD, ca: bool | str = False, **extra):
    pw_file = tmp_path / "auth" / "password.hash"
    if password is not None:
        pw_file.parent.mkdir(parents=True, exist_ok=True)
        pw_file.write_text(auth.hash_password(password, n=2**10) + "\n")
    ca_file = ""
    if ca:
        tmp_path.mkdir(parents=True, exist_ok=True)
        ca_path = tmp_path / "ca.crt"
        ca_path.write_text(ca if isinstance(ca, str) else _pem(CERT_DER))
        ca_file = str(ca_path)
    return SimpleNamespace(othex_password_file=str(pw_file), othex_ca_cert_path=ca_file, **extra)


def _build_app(cfg) -> FastAPI:
    app = FastAPI()

    @app.get("/api/thing")
    async def thing():
        return {"ok": True}

    @app.websocket("/api/ws")
    async def ws(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_json({"ok": True})
        await websocket.close()

    @app.websocket("/api/ws-echo")
    async def ws_echo(websocket: WebSocket) -> None:
        await websocket.accept()
        try:
            while True:
                await websocket.send_text("pong:" + await websocket.receive_text())
        except WebSocketDisconnect:
            pass

    # Mirror main.py: core basic auth first, then the Othex hooks.
    add_optional_basic_auth_middleware(
        app,
        SimpleNamespace(
            basic_auth_enabled=bool(getattr(cfg, "basic_auth_username", "")),
            basic_auth_username=getattr(cfg, "basic_auth_username", ""),
            basic_auth_password=getattr(cfg, "basic_auth_password", ""),
        ),
    )
    pwa.install(app)
    auth.install(app, cfg)

    # Like the core SPA fallback, registered after the hooks.
    @app.get("/{path:path}")
    async def spa(path: str):
        return {"spa": path}

    return app


def _client(app) -> TestClient:
    return TestClient(app, base_url="https://testserver")


def _login(client, password=PASSWORD):
    return client.post("/api/othex/login", json={"password": password})


# ── Hashing ───────────────────────────────────────────────────────────────


def test_hash_format_and_verify():
    encoded = auth.hash_password("s3cret-pass", n=2**10)
    scheme, n, r, p, salt, digest = encoded.split("$")
    assert (scheme, n, r, p) == ("scrypt", "1024", "8", "1")
    assert salt and digest
    assert auth.verify_password("s3cret-pass", encoded)
    assert not auth.verify_password("s3cret-pasS", encoded)
    # Random salt: same password, different encoding.
    assert auth.hash_password("s3cret-pass", n=2**10) != encoded


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "plain",
        "bcrypt$1$2$3$4$5",
        "scrypt$1000$8$1$AAAA$AAAA",
        "scrypt$1024$8$1$$",
        "scrypt$x$8$1$a$b",
    ],
)
def test_verify_rejects_malformed_hashes(bad):
    assert auth.verify_password("anything", bad) is False


# ── Login flow ────────────────────────────────────────────────────────────


def test_login_with_right_password_sets_secure_cookie(tmp_path):
    app = _build_app(_cfg(tmp_path))
    with _client(app) as client:
        assert client.get("/api/thing").status_code == 401
        resp = _login(client)
        assert resp.status_code == 200
        cookie = resp.headers["set-cookie"]
        assert cookie.startswith(f"{auth.COOKIE_NAME}=")
        lowered = cookie.lower()
        for flag in ("httponly", "secure", "samesite=strict", "path=/", "max-age=2592000"):
            assert flag in lowered
        assert client.get("/api/thing").json() == {"ok": True}

        out = client.post("/api/othex/logout", headers={"accept": "application/json"})
        assert out.status_code == 200
        assert client.get("/api/thing").status_code == 401


def test_wrong_password_is_refused(tmp_path):
    app = _build_app(_cfg(tmp_path))
    with _client(app) as client:
        resp = _login(client, "not the password")
        assert resp.status_code == 401
        assert "set-cookie" not in resp.headers
        assert client.get("/api/thing").status_code == 401


def test_form_login_redirects_to_safe_next(tmp_path):
    app = _build_app(_cfg(tmp_path))
    with _client(app) as client:
        resp = client.post(
            "/api/othex/login",
            data={"password": PASSWORD, "next": "//evil.example/x"},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert resp.headers["location"] == "/"
        resp = client.post(
            "/api/othex/login",
            data={"password": PASSWORD, "next": "/#channel/abc"},
            follow_redirects=False,
        )
        assert resp.headers["location"] == "/#channel/abc"


def test_form_login_wrong_password_shows_page(tmp_path):
    app = _build_app(_cfg(tmp_path))
    with _client(app) as client:
        resp = client.post("/api/othex/login", data={"password": "nope"}, follow_redirects=False)
        assert resp.status_code == 401
        assert "text/html" in resp.headers["content-type"]
        assert "did not work. Check it and try again." in resp.text


def test_cookie_tamper_is_rejected(tmp_path):
    app = _build_app(_cfg(tmp_path))
    with _client(app) as client:
        token = _login(client).cookies[auth.COOKIE_NAME]
        client.cookies.clear()

        payload, _, sig = token.rpartition(".")
        _, issued, nonce = payload.split(".")
        forged = [
            f"v1.{int(issued) + 1}.{nonce}.{sig}",  # changed issue time
            f"{payload}.{sig[:-2]}AA",  # changed signature
            f"{payload}.",  # no signature
            "v1.1.2",
            "garbage",
        ]
        for value in forged:
            resp = client.get("/api/thing", headers={"cookie": f"{auth.COOKIE_NAME}={value}"})
            assert resp.status_code == 401, value
        ok = client.get("/api/thing", headers={"cookie": f"{auth.COOKIE_NAME}={token}"})
        assert ok.status_code == 200


def test_session_expires_and_password_change_signs_out(tmp_path):
    cfg = _cfg(tmp_path)
    store = auth.AuthStore(cfg.othex_password_file)
    token = store.issue_session(now=1_000_000)
    assert store.session_valid(token, now=1_000_000 + 3600)
    assert not store.session_valid(token, now=1_000_000 + auth.SESSION_TTL_SECONDS + 1)

    fresh = store.issue_session()
    assert store.session_valid(fresh)
    pw_file = tmp_path / "auth" / "password.hash"
    pw_file.write_text(auth.hash_password("another password", n=2**10) + "\n")
    os.utime(pw_file, (1, 1))  # force a new mtime even on coarse clocks
    assert not store.session_valid(fresh)


def test_session_key_file_is_private_and_stable(tmp_path):
    cfg = _cfg(tmp_path)
    store = auth.AuthStore(cfg.othex_password_file)
    secret = store.secret()
    key_file = auth.session_key_path(store.password_file)
    if UNIX_MODES:
        assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
    assert auth.AuthStore(cfg.othex_password_file).secret() == secret


# ── Middleware coverage ───────────────────────────────────────────────────


def test_websocket_rejected_without_cookie(tmp_path):
    app = _build_app(_cfg(tmp_path))
    with _client(app) as client:
        with pytest.raises(WebSocketDenialResponse) as exc_info:
            with client.websocket_connect("/api/ws"):
                pass
        assert exc_info.value.status_code == 401

        _login(client)
        token = client.cookies[auth.COOKIE_NAME]
        with client.websocket_connect(
            "/api/ws", headers={"cookie": f"{auth.COOKIE_NAME}={token}"}
        ) as ws:
            assert ws.receive_json() == {"ok": True}


@pytest.mark.parametrize("path", sorted(auth.EXEMPT_PATHS - {auth.LOGIN_API_PATH}))
def test_exempt_paths_need_no_cookie(tmp_path, path):
    app = _build_app(_cfg(tmp_path, ca=True))
    with _client(app) as client:
        resp = client.get(path, follow_redirects=False)
        assert resp.status_code == 200, path


def test_every_manifest_icon_is_public():
    # The install prompt fetches icons before any login, so each one must be exempt.
    for entry in pwa.build_manifest("/")["icons"]:
        assert entry["src"] in auth.EXEMPT_PATHS, entry["src"]


@pytest.mark.parametrize("name", ["othex-maskable-192.png", "othex-maskable-512.png"])
def test_maskable_icons_served_as_images_without_a_cookie(tmp_path, name):
    from app.frontend_static import register_frontend_static_routes

    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html></html>")
    png = b"\x89PNG\r\n\x1a\n" + b"\0" * 16
    (dist / name).write_bytes(png)
    app = FastAPI()
    pwa.install(app)
    auth.install(app, _cfg(tmp_path))
    assert register_frontend_static_routes(app, dist)
    with _client(app) as client:
        resp = client.get(f"/{name}", follow_redirects=False)
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "image/png"
        assert resp.content == png
        # Still locked: the app shell next to it.
        assert client.get("/", follow_redirects=False).status_code == 401


@pytest.mark.parametrize(
    "path",
    ["/", "/api/thing", "/assets/index.js", "/othex/login/../x", "/sw.js/x", "/api/othex/logout"],
)
def test_other_paths_need_a_cookie(tmp_path, path):
    app = _build_app(_cfg(tmp_path))
    with _client(app) as client:
        resp = client.get(path, follow_redirects=False)
        assert resp.status_code == 401, path


def test_html_navigation_redirects_to_login(tmp_path):
    app = _build_app(_cfg(tmp_path))
    with _client(app) as client:
        resp = client.get("/settings?x=1", headers={"accept": "text/html"}, follow_redirects=False)
        assert resp.status_code == 303
        assert resp.headers["location"] == "/othex/login?next=%2Fsettings%3Fx%3D1"
        page = client.get(resp.headers["location"])
        assert page.status_code == 200
        assert 'name="password"' in page.text
        assert 'value="/settings?x=1"' in page.text


def test_login_page_ca_help_and_download(tmp_path):
    app = _build_app(_cfg(tmp_path, ca=True))
    with _client(app) as client:
        page = client.get("/othex/login")
        assert "Seeing a certificate warning?" in page.text
        assert "/othex/ca.crt" in page.text
        cert = client.get("/othex/ca.crt")
        assert cert.status_code == 200
        assert cert.headers["content-type"].startswith("application/x-x509-ca-cert")
        assert b"BEGIN CERTIFICATE" in cert.content

    app = _build_app(_cfg(tmp_path / "noca"))
    with _client(app) as client:
        assert "certificate warning" not in client.get("/othex/login").text
        assert client.get("/othex/ca.crt").status_code == 404


def test_login_page_has_no_bold(tmp_path):
    page = auth.render_login_page(ca=True)
    assert "bold" not in page
    for weight in ("600", "700", "800", "900"):
        assert f"font-weight: {weight}" not in page


def test_login_page_helps_typing_the_password():
    page = auth.render_login_page(ca=False)
    # The keyboard resizes the page instead of covering the button.
    assert "interactive-widget=resizes-content" in page
    # Show/hide button, a Caps Lock hint and the glyph.
    assert 'id="eye"' in page and 'aria-label="Show password"' in page
    assert 'aria-pressed="false"' in page
    assert "Caps Lock is on." in page and 'id="caps" hidden' in page
    assert 'class="glyph"' in page and 'href="/favicon.svg"' in page
    # Calm look: the field has no border line.
    assert "border: 1px" not in page
    assert "{" in page and "{{" not in page  # template braces rendered


def test_login_failure_says_what_to_do(tmp_path):
    page = auth.render_login_page(
        message="That password did not work. Check it and try again.", ca=False
    )
    assert 'role="alert">That password did not work. Check it and try again.<' in page


def test_missing_password_file_fails_closed(tmp_path):
    app = _build_app(_cfg(tmp_path, password=None))
    with _client(app) as client:
        assert client.get("/api/thing").status_code == 401
        assert _login(client, "").status_code == 401
        assert "No password is set yet" in client.get("/othex/login").text


# ── Rate limit ────────────────────────────────────────────────────────────


def test_rate_limit_after_five_failures(tmp_path):
    app = _build_app(_cfg(tmp_path))
    with _client(app) as client:
        for _ in range(auth.RATE_LIMIT_FAILURES):
            assert _login(client, "wrong").status_code == 401
        blocked = _login(client)  # even the right password waits
        assert blocked.status_code == 429
        assert int(blocked.headers["retry-after"]) > 0
        assert auth.COOKIE_NAME not in client.cookies


def test_limiter_window_expires_and_success_resets():
    limiter = auth.LoginLimiter(limit=5, window=300)
    for i in range(5):
        assert limiter.retry_after("10.0.0.1", now=100 + i) == 0
        limiter.record_failure("10.0.0.1", now=100 + i)
    assert limiter.retry_after("10.0.0.1", now=110) > 0
    assert limiter.retry_after("10.0.0.2", now=110) == 0  # per IP
    assert limiter.retry_after("10.0.0.1", now=405) == 0  # window passed

    limiter.record_failure("10.0.0.3", now=1)
    limiter.reset("10.0.0.3")
    assert limiter.retry_after("10.0.0.3", now=2) == 0


# ── Core behavior and ordering ────────────────────────────────────────


def test_no_password_file_keeps_core_basic_auth(tmp_path):
    cfg = SimpleNamespace(
        othex_password_file="",
        othex_ca_cert_path="",
        basic_auth_username="mesh",
        basic_auth_password="secret",
    )
    app = _build_app(cfg)
    assert any(m.cls is BasicAuthMiddleware for m in app.user_middleware)
    assert not any(m.cls is auth.OthexAuthMiddleware for m in app.user_middleware)
    with _client(app) as client:
        assert client.get("/api/thing").status_code == 401
        assert client.get("/api/thing", auth=("mesh", "secret")).status_code == 200


def test_no_password_file_and_no_basic_auth_is_open(tmp_path):
    cfg = SimpleNamespace(othex_password_file="", othex_ca_cert_path="")
    app = _build_app(cfg)
    with _client(app) as client:
        assert client.get("/api/thing").status_code == 200


def test_password_login_replaces_basic_auth_and_is_outermost(tmp_path):
    cfg = _cfg(tmp_path, basic_auth_username="mesh", basic_auth_password="secret")
    app = _build_app(cfg)
    classes = [m.cls for m in app.user_middleware]
    assert BasicAuthMiddleware not in classes
    assert classes[0] is auth.OthexAuthMiddleware
    with _client(app) as client:
        assert client.get("/api/thing", auth=("mesh", "secret")).status_code == 401
        _login(client)
        assert client.get("/api/thing").status_code == 200


def test_main_app_installs_hooks():
    from app.main import app

    paths = [getattr(r, "path", "") for r in app.router.routes]
    for p in ("/othex/ca.crt", "/site.webmanifest"):
        assert p in paths
    # Othex routes come before the core app's manifest and the SPA catch-all.
    first_manifest = paths.index("/site.webmanifest")
    assert app.router.routes[first_manifest].endpoint.__module__ == "app.othex.pwa"
    if "/{path:path}" in paths:
        assert paths.index("/othex/ca.crt") < paths.index("/{path:path}")


# ── Manifest ──────────────────────────────────────────────────────────────


def test_manifest_is_installable(tmp_path):
    app = _build_app(_cfg(tmp_path))
    with _client(app) as client:
        resp = client.get("/site.webmanifest")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/manifest+json")
    data = resp.json()
    assert data["name"] == "Othex Mesh"
    assert data["display"] == "standalone"
    assert data["start_url"] == "https://testserver/"
    assert data["theme_color"] == data["background_color"] == "#0c0c0e"
    any_sizes = {i["sizes"] for i in data["icons"] if i["purpose"] == "any"}
    assert {"192x192", "512x512"} <= any_sizes
    maskable = {i["src"] for i in data["icons"] if i["purpose"] == "maskable"}
    assert maskable == {
        "https://testserver/othex-maskable-192.png",
        "https://testserver/othex-maskable-512.png",
    }
    assert any(i["type"] == "image/svg+xml" for i in data["icons"])
    public = Path(__file__).resolve().parents[2] / "frontend" / "public"
    for name in ("othex-maskable-192.png", "othex-maskable-512.png", "favicon.svg"):
        assert (public / name).is_file(), name


# ── CLI ───────────────────────────────────────────────────────────────────


def test_cli_set_password_writes_private_file(tmp_path, monkeypatch):
    target = tmp_path / "cfg" / "password.hash"
    monkeypatch.setattr("sys.stdin", io.StringIO("a fine password\n"))
    assert auth.main(["set-password", "--file", str(target)]) == 0
    if UNIX_MODES:
        assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert auth.verify_password("a fine password", target.read_text())
    key_file = auth.session_key_path(target)
    if UNIX_MODES:
        assert stat.S_IMODE(key_file.stat().st_mode) == 0o600


def test_cli_rejects_short_password(tmp_path, monkeypatch):
    target = tmp_path / "password.hash"
    monkeypatch.setattr("sys.stdin", io.StringIO("short\n"))
    with pytest.raises(SystemExit):
        auth.main(["set-password", "--file", str(target)])
    assert not target.exists()


# ── CA endpoint ────────────────────────────────────────


def test_ca_route_serves_only_certificates_and_shows_fingerprint(tmp_path):
    app = _build_app(_cfg(tmp_path, ca=True))
    with _client(app) as client:
        cert = client.get("/othex/ca.crt")
        assert cert.status_code == 200
        assert cert.text.count("BEGIN CERTIFICATE") == 1
        assert "othex-ca.crt" in cert.headers["content-disposition"]
        page = client.get("/othex/login").text
        assert _fp(CERT_DER) in page
        assert "fingerprint" in page


@pytest.mark.parametrize(
    "content",
    [
        _pem(b"0\x03\x02\x01\x02", "PRIVATE KEY"),
        _pem(b"0\x03\x02\x01\x02", "EC PRIVATE KEY"),
        _pem(CERT_DER) + _pem(b"0\x03\x02\x01\x02", "PRIVATE KEY"),
        _pem(CERT_DER) + _pem(b"0\x03\x02\x01\x02", "EC PARAMETERS"),
        "subject=CN=x\n" + _pem(CERT_DER),
        _pem(b"not a der sequence"),
        _pem(NOT_A_CERT_DER),
        _pem(CERT_DER) + _pem(NOT_A_CERT_DER),
        "-----BEGIN CERTIFICATE-----\n!!!!\n-----END CERTIFICATE-----\n",
        " \n",
    ],
    # stable ids: CERT_DER is generated per process, and xdist workers must agree
    ids=lambda content: hashlib.sha256(
        content.replace(_pem(CERT_DER), "<cert>").encode()
    ).hexdigest()[:10],
)
def test_ca_route_refuses_key_material_and_non_certificates(tmp_path, content, caplog):
    app = _build_app(_cfg(tmp_path, ca=content))
    with _client(app) as client:
        resp = client.get("/othex/ca.crt")
        assert resp.status_code == 404
        assert b"PRIVATE" not in resp.content
        assert "certificate warning" not in client.get("/othex/login").text
    assert any("not serving it" in r.message for r in caplog.records)


def test_ca_route_refuses_binary_der_and_huge_files(tmp_path):
    ca = tmp_path / "ca.der"
    ca.write_bytes(CERT_DER)
    assert auth.load_ca_certificates(ca) is None
    ca.write_text(_pem(CERT_DER) * 2000)
    assert auth.load_ca_certificates(ca) is None


def test_ca_bundle_lists_every_certificate_fingerprint(tmp_path):
    second = _make_cert_der("Othex Test CA 2")
    ca = tmp_path / "chain.crt"
    ca.write_text(_pem(CERT_DER) + "\n" + _pem(second))
    pem, fps = auth.load_ca_certificates(ca)
    assert fps == [_fp(CERT_DER), _fp(second)]
    assert pem.count("BEGIN CERTIFICATE") == 2


# ── Login body cap ──────────────────────────────────────


def test_login_body_over_limit_is_413_before_reading_it_all(tmp_path):
    app = _build_app(_cfg(tmp_path))
    with _client(app) as client:
        big = client.post("/api/othex/login", json={"password": "x" * 9000})
        assert big.status_code == 413
        declared = client.post(
            "/api/othex/login",
            content=b"{}",
            headers={"content-type": "application/json", "content-length": "999999"},
        )
        assert declared.status_code == 413

        def chunks():
            yield b"password="
            for _ in range(10):
                yield b"x" * 1024

        streamed = client.post(
            "/api/othex/login",
            content=chunks(),
            headers={"content-type": "application/x-www-form-urlencoded"},
        )
        assert streamed.status_code == 413
        assert "text/html" in streamed.headers["content-type"]
        # Oversized bodies never reach the password check or the limiter.
        for _ in range(auth.RATE_LIMIT_FAILURES + 1):
            client.post("/api/othex/login", json={"password": "y" * 9000})
        assert _login(client).status_code == 200


# ── Atomic limiter + bounded scrypt ─────────────────────


def test_limiter_reserve_counts_before_the_check():
    limiter = auth.LoginLimiter(limit=3, window=300)
    assert [limiter.reserve("ip", now=10) for _ in range(3)] == [0, 0, 0]
    assert limiter.reserve("ip", now=10) > 0
    limiter.reset("ip")  # a right password clears the reservations
    assert limiter.reserve("ip", now=11) == 0


async def test_concurrent_logins_cannot_beat_the_limit(tmp_path, monkeypatch):
    app = _build_app(_cfg(tmp_path))
    lock = threading.Lock()
    seen = {"active": 0, "peak": 0, "calls": 0}

    def slow_wrong(self, password):
        with lock:
            seen["active"] += 1
            seen["calls"] += 1
            seen["peak"] = max(seen["peak"], seen["active"])
        time.sleep(0.05)
        with lock:
            seen["active"] -= 1
        return None

    monkeypatch.setattr(auth.AuthStore, "verified_hash", slow_wrong)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="https://testserver") as client:
        results = await asyncio.gather(
            *[client.post("/api/othex/login", json={"password": "wrong"}) for _ in range(12)]
        )
    codes = [r.status_code for r in results]
    assert codes.count(401) == auth.RATE_LIMIT_FAILURES
    assert codes.count(429) == 12 - auth.RATE_LIMIT_FAILURES
    assert seen["calls"] == auth.RATE_LIMIT_FAILURES
    assert seen["peak"] <= auth.SCRYPT_CONCURRENCY


# ── Websocket session end + server-side logout ──────────


def _ws_session(client):
    token = _login(client).cookies[auth.COOKIE_NAME]
    ws = client.websocket_connect("/api/ws-echo", headers={"cookie": f"{auth.COOKIE_NAME}={token}"})
    return token, ws


def _assert_closed_for_session(ws):
    ws.send_text("ping")
    with pytest.raises(WebSocketDisconnect) as exc_info:
        ws.receive_text()
    assert exc_info.value.code == auth.WS_SESSION_ENDED_CODE


def test_open_websocket_closes_when_password_changes(tmp_path):
    app = _build_app(_cfg(tmp_path))
    with _client(app) as client:
        _, conn = _ws_session(client)
        with conn as ws:
            ws.send_text("a")
            assert ws.receive_text() == "pong:a"
            pw_file = tmp_path / "auth" / "password.hash"
            pw_file.write_text(auth.hash_password("another password", n=2**10) + "\n")
            os.utime(pw_file, (1, 1))
            _assert_closed_for_session(ws)


def test_open_websocket_closes_when_session_expires(tmp_path, monkeypatch):
    app = _build_app(_cfg(tmp_path))
    with _client(app) as client:
        _, conn = _ws_session(client)
        with conn as ws:
            ws.send_text("a")
            assert ws.receive_text() == "pong:a"
            later = time.time() + auth.SESSION_TTL_SECONDS + 5
            monkeypatch.setattr(auth, "_wall", lambda: later)
            _assert_closed_for_session(ws)


def test_logout_revokes_on_the_server_and_closes_sockets(tmp_path):
    cfg = _cfg(tmp_path)
    app = _build_app(cfg)
    with _client(app) as client:
        token, conn = _ws_session(client)
        with conn as ws:
            ws.send_text("a")
            assert ws.receive_text() == "pong:a"
            out = client.post("/api/othex/logout", headers={"accept": "application/json"})
            assert out.status_code == 200
            _assert_closed_for_session(ws)
        # The old cookie value no longer works, even if a copy was kept.
        replay = client.get("/api/thing", headers={"cookie": f"{auth.COOKIE_NAME}={token}"})
        assert replay.status_code == 401
        # Other sessions are untouched.
        assert _login(client).status_code == 200
        assert client.get("/api/thing").status_code == 200
    # The revocation survives a restart.
    store = auth.AuthStore(cfg.othex_password_file)
    assert not store.session_valid(token)
    revoked = auth.revoked_path(store.password_file)
    if UNIX_MODES:
        assert stat.S_IMODE(revoked.stat().st_mode) == 0o600


def test_new_session_key_signs_everyone_out(tmp_path):
    cfg = _cfg(tmp_path)
    store = auth.AuthStore(cfg.othex_password_file)
    token = store.issue_session()
    assert store.session_valid(token)
    auth.session_key_path(store.password_file).unlink()
    assert not store.session_valid(token)
    assert store.session_valid(store.issue_session())


async def test_websocket_guard_closes_on_server_send(tmp_path):
    store = auth.AuthStore(_cfg(tmp_path).othex_password_file)
    token = store.issue_session()
    sent: list[dict] = []

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "websocket.receive", "text": "x"}

    guarded_receive, guarded_send = auth.OthexAuthMiddleware(None, store=store)._guard_websocket(
        token, receive, send
    )
    await guarded_send({"type": "websocket.send", "text": "a"})
    assert sent[-1] == {"type": "websocket.send", "text": "a"}
    assert store.revoke_session(token)
    with pytest.raises(OSError):
        await guarded_send({"type": "websocket.send", "text": "b"})
    assert sent[-1]["type"] == "websocket.close"
    assert sent[-1]["code"] == auth.WS_SESSION_ENDED_CODE
    assert (await guarded_receive())["type"] == "websocket.disconnect"
    await guarded_send({"type": "websocket.close", "code": 1000})  # no second close
    assert len(sent) == 2


# ── Login bound to one password generation ──────────────────


def _change_password(cfg, new_password: str = "a newer password") -> None:
    pw_file = Path(cfg.othex_password_file)
    pw_file.write_text(auth.hash_password(new_password, n=2**10) + "\n")
    os.utime(pw_file, (1, 1))


def test_issue_session_is_bound_to_the_checked_password(tmp_path):
    cfg = _cfg(tmp_path)
    store = auth.AuthStore(cfg.othex_password_file)
    checked = store.verified_hash(PASSWORD)
    assert checked and store.verified_hash("not the password") is None
    assert store.session_valid(store.issue_session(pw_hash=checked))
    _change_password(cfg)
    with pytest.raises(auth.CredentialsChanged):
        store.issue_session(pw_hash=checked)
    assert store.session_valid(store.issue_session())


def test_login_refused_when_password_changes_during_the_check(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    app = _build_app(cfg)
    real_verify = auth.verify_password

    def verify_then_change(password, encoded):
        ok = real_verify(password, encoded)
        _change_password(cfg)  # someone runs set-password meanwhile
        return ok

    monkeypatch.setattr(auth, "verify_password", verify_then_change)
    with _client(app) as client:
        resp = _login(client)
        assert resp.status_code == 401
        assert auth.COOKIE_NAME not in resp.cookies
        assert client.get("/api/thing").status_code == 401


# ── Revocations shared, merged, and failures reported ───────


def test_revocations_are_reloaded_and_merged(tmp_path):
    cfg = _cfg(tmp_path)
    a = auth.AuthStore(cfg.othex_password_file)
    b = auth.AuthStore(cfg.othex_password_file)
    t1, t2, t3 = a.issue_session(), a.issue_session(), a.issue_session()
    assert b.session_valid(t1) and b.session_valid(t2)  # b has its list loaded
    assert a.revoke_session(t1)
    assert not b.session_valid(t1)  # b notices the file changed
    assert b.revoke_session(t2)  # and keeps a's entry when it writes
    assert not a.session_valid(t1) and not a.session_valid(t2)
    assert a.session_valid(t3)
    saved = json.loads(auth.revoked_path(a.password_file).read_text())
    assert len(saved) == 2


def test_logout_reports_a_failed_save_and_retries_it(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    app = _build_app(cfg)
    with _client(app) as client:
        first = _login(client).cookies[auth.COOKIE_NAME]

        def disk_full(path, text):
            raise OSError("No space left on device")

        monkeypatch.setattr(auth, "_write_private", disk_full)
        out = client.post("/api/othex/logout", headers={"accept": "application/json"})
        assert out.status_code == 500
        assert "could not save" in out.json()["detail"]
        # Still refused by this process.
        replay = client.get("/api/thing", headers={"cookie": f"{auth.COOKIE_NAME}={first}"})
        assert replay.status_code == 401
        monkeypatch.undo()

        second = _login(client).cookies[auth.COOKIE_NAME]
        assert client.post("/api/othex/logout", headers={"accept": "application/json"}).is_success
    # Both sign-outs are on disk now (the failed one was retried).
    store = auth.AuthStore(cfg.othex_password_file)
    assert not store.session_valid(first)
    assert not store.session_valid(second)


# ── Cross-origin requests ─────────────────────────

CROSS = [
    {"origin": "https://evil.example"},
    {"origin": "https://testserver:8443"},  # another service on this host
    {"origin": "http://testserver"},
    {"origin": "null"},
    {"sec-fetch-site": "same-site", "sec-fetch-mode": "cors"},
    {"sec-fetch-site": "cross-site", "sec-fetch-mode": "no-cors"},
    {
        "sec-fetch-site": "cross-site",
        "sec-fetch-mode": "navigate",
        "origin": "https://evil.example",
    },
]


@pytest.mark.parametrize("headers", CROSS)
def test_cross_origin_requests_are_refused_even_with_a_cookie(tmp_path, headers):
    app = _build_app(_cfg(tmp_path))
    with _client(app) as client:
        assert _login(client).status_code == 200
        resp = client.get("/api/thing", headers=headers)
        assert resp.status_code == 403
        assert resp.json() == {"detail": auth.CROSS_ORIGIN_DETAIL}
        assert "access-control-allow-origin" not in resp.headers
        assert client.post("/api/othex/logout", headers=headers).status_code == 403
        assert client.get("/api/thing").status_code == 200  # still signed in


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"origin": "https://testserver"},
        {"origin": "https://TESTSERVER:443"},
        {"sec-fetch-site": "same-origin", "sec-fetch-mode": "cors"},
        {"sec-fetch-site": "none", "sec-fetch-mode": "navigate"},
        # A link from elsewhere still opens the app (it cannot read the page).
        {"sec-fetch-site": "same-site", "sec-fetch-mode": "navigate"},
    ],
)
def test_same_origin_and_plain_requests_still_work(tmp_path, headers):
    app = _build_app(_cfg(tmp_path))
    with _client(app) as client:
        assert _login(client).status_code == 200
        assert client.get("/api/thing", headers=headers).status_code == 200


def test_cross_site_login_posts_do_not_burn_the_rate_limit(tmp_path):
    app = _build_app(_cfg(tmp_path))
    with _client(app) as client:
        for _ in range(auth.RATE_LIMIT_FAILURES + 2):
            resp = client.post(
                "/api/othex/login",
                data={"password": "guess"},
                headers={"origin": "https://evil.example", "sec-fetch-site": "cross-site"},
            )
            assert resp.status_code == 403
        login = client.post(
            "/api/othex/login",
            json={"password": PASSWORD},
            headers={"origin": "https://testserver", "sec-fetch-site": "same-origin"},
        )
        assert login.status_code == 200
        # Public files stay public from anywhere.
        assert client.get(
            "/robots.txt", headers={"origin": "https://evil.example"}
        ).status_code in {
            200,
            404,
        }


def test_cross_origin_websocket_is_refused(tmp_path):
    app = _build_app(_cfg(tmp_path))
    with _client(app) as client:
        token = _login(client).cookies[auth.COOKIE_NAME]
        cookie = {"cookie": f"{auth.COOKIE_NAME}={token}"}
        with pytest.raises(WebSocketDenialResponse) as denied:
            with client.websocket_connect(
                "/api/ws", headers={**cookie, "origin": "https://evil.example"}
            ):
                pass
        assert denied.value.status_code == 403
        with client.websocket_connect(
            "/api/ws", headers={**cookie, "origin": "https://testserver"}
        ) as ws:
            assert ws.receive_json() == {"ok": True}


def test_password_login_turns_off_credentialed_cors(tmp_path):
    def app_with_cors() -> FastAPI:
        app = FastAPI()
        app.add_middleware(
            CORSMiddleware,
            allow_origins=["*"],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
        return app

    def cors_kwargs(app):
        return next(m.kwargs for m in app.user_middleware if m.cls is CORSMiddleware)

    with_login = app_with_cors()
    auth.install(with_login, _cfg(tmp_path))
    assert cors_kwargs(with_login)["allow_credentials"] is False

    without = app_with_cors()
    auth.install(without, SimpleNamespace(othex_password_file="", othex_ca_cert_path=""))
    assert cors_kwargs(without)["allow_credentials"] is True  # core unchanged


def test_session_probe_tells_the_ui_whether_login_is_on(tmp_path):
    app = _build_app(_cfg(tmp_path))
    with _client(app) as client:
        assert client.get("/api/othex/session").status_code == 401
        _login(client)
        assert client.get("/api/othex/session").json() == {"login": True}
    open_app = _build_app(SimpleNamespace(othex_password_file="", othex_ca_cert_path=""))
    with _client(open_app) as client:
        assert client.get("/api/othex/session").json() == {"login": False}
