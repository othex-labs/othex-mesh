"""meshpic proxy: limits, type checks, retention, errors, logs and the cookie file.

Everything runs against tests/othex/meshpic_mock.py. Nothing reaches meshpic.org.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import struct
import sys
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from app.othex import meshpic
from tests.othex.meshpic_mock import MeshpicMock


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + b"\x00\x00\x00\x00"


def _png(*extra: bytes) -> bytes:
    ihdr = _png_chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
    return (
        b"\x89PNG\r\n\x1a\n"
        + ihdr
        + b"".join(extra)
        + _png_chunk(b"IDAT", b"SECRET-PIXELS-PNG")
        + _png_chunk(b"IEND", b"")
    )


def _jpeg(*segments: bytes) -> bytes:
    jfif = b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    return b"\xff\xd8" + jfif + b"".join(segments) + b"\xff\xda\x00\x02SECRET-PIXELS-JPEG\xff\xd9"


def _webp_chunk(kind: bytes, data: bytes) -> bytes:
    return kind + struct.pack("<I", len(data)) + data + (b"\x00" if len(data) % 2 else b"")


def _webp(*chunks: bytes) -> bytes:
    body = b"WEBP" + b"".join(chunks)
    return b"RIFF" + struct.pack("<I", len(body)) + body


GIF_FRAME = b"\x2c" + b"\x00" * 4 + b"\x02\x00\x02\x00\x00" + b"\x02\x02\x4c\x01\x00"
GIF_CONTROL = b"\x21\xf9\x04\x00\x0a\x00\x00\x00"
GIF_LOOP = b"\x21\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00"


def _gif(*blocks: bytes) -> bytes:
    return b"GIF89a\x02\x00\x02\x00\x00\x00\x00" + b"".join(blocks) + b"\x3b"


PNG = _png()
JPEG = _jpeg()
GIF = _gif(GIF_LOOP, GIF_CONTROL, GIF_FRAME, GIF_CONTROL, GIF_FRAME)
WEBP = _webp(_webp_chunk(b"VP8 ", b"\x00" * 32))


def test_the_docker_image_keeps_the_session_in_the_data_folder():
    """Else it is gone with every update of the container."""
    root = Path(__file__).resolve().parents[2]
    lines = (root / "Dockerfile").read_text(encoding="utf-8").splitlines()
    assert "ENV MESHCORE_OTHEX_MESHPIC_STATE=/app/data/meshpic-session.json" in lines
    compose = (root / "docker-compose.example.yml").read_text(encoding="utf-8")
    assert ":/app/data" in compose


@pytest.fixture
def mock(monkeypatch, tmp_path):
    m = MeshpicMock()
    meshpic.reset_for_tests()
    monkeypatch.setenv(
        "MESHCORE_OTHEX_MESHPIC_STATE", str(tmp_path / "cfg" / "meshpic-session.json")
    )
    monkeypatch.setattr(meshpic, "_transport", httpx.MockTransport(m.handler))
    yield m
    meshpic.reset_for_tests()


@pytest.fixture
async def api(mock):
    app = FastAPI()
    app.include_router(meshpic.router, prefix="/api/othex")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client


async def _upload(api, data=PNG, ctype="image/png", hours=24):
    return await api.post(
        f"/api/othex/meshpic/upload?retention_hours={hours}",
        content=data,
        headers={"content-type": ctype},
    )


# --------------------------------------------------------------------- upload


async def test_upload_returns_short_link_and_sends_ui_headers(api, mock):
    resp = await _upload(api)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["link"] == "https://meshpic.org/" + body["short_id"]
    assert len(body["link"].encode()) <= 40
    assert body["retention_hours"] == 24 and body["retention_applied"] is True
    assert mock.bodies == [PNG]

    post = [r for r in mock.requests if r.method == "POST"][0]
    assert post.url == "https://meshpic.org/upload"
    assert post.headers["x-meshpic-ui"] == "1"
    assert post.headers["x-csrf-token"]
    assert post.headers["origin"] == "https://meshpic.org"
    assert b'filename="image.png"' in post.content
    # Default 24 h matches meshpic's own default: no retention call needed.
    assert not [r for r in mock.requests if r.method == "PATCH"]


@pytest.mark.parametrize("hours", [1, 6, 72, 168])
async def test_retention_is_set_after_upload(api, mock, hours):
    resp = await _upload(api, hours=hours)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["retention_hours"] == hours and body["retention_applied"] is True
    rec = mock.uploads[body["short_id"]]
    assert rec["retention_hours"] == hours
    patch = [r for r in mock.requests if r.method == "PATCH"][0]
    assert patch.url.path == f"/_ui/my-images/{body['short_id']}"
    assert json.loads(patch.content) == {"retention_hours": hours}


@pytest.mark.parametrize("hours", [0, 2, 25, 500, -1])
async def test_bad_retention_is_refused_without_calling_meshpic(api, mock, hours):
    resp = await _upload(api, hours=hours)
    assert resp.status_code == 422
    assert mock.requests == []


async def test_retention_failure_is_reported_not_fatal(api, mock):
    real = mock.handler

    def handler(request):
        if request.method == "PATCH":
            return httpx.Response(500, text="boom")
        return real(request)

    meshpic._transport = httpx.MockTransport(handler)
    resp = await _upload(api, hours=1)
    assert resp.status_code == 200
    assert resp.json()["retention_applied"] is False


@pytest.mark.parametrize(
    ("data", "ctype"),
    [(PNG, "image/png"), (JPEG, "image/jpeg"), (GIF, "image/gif"), (WEBP, "image/webp")],
)
async def test_each_allowed_type_uploads(api, mock, data, ctype):
    resp = await _upload(api, data=data, ctype=ctype)
    assert resp.status_code == 200, resp.text
    ext = meshpic.ALLOWED_TYPES[ctype]
    post = [r for r in mock.requests if r.method == "POST"][0]
    assert f'filename="image.{ext}"'.encode() in post.content


@pytest.mark.parametrize(
    ("data", "ctype"),
    [
        (PNG, "image/svg+xml"),
        (b"<svg xmlns='http://www.w3.org/2000/svg'/>", "image/png"),
        (JPEG, "image/png"),  # declared type must match the bytes
        (b"%PDF-1.7", "application/pdf"),
        (PNG, "text/html"),
        (PNG, ""),
    ],
)
async def test_wrong_type_is_refused_before_meshpic(api, mock, data, ctype):
    resp = await _upload(api, data=data, ctype=ctype)
    assert resp.status_code == 415
    assert mock.requests == []


async def test_empty_body_is_refused(api, mock):
    resp = await _upload(api, data=b"")
    assert resp.status_code in (400, 415)
    assert mock.requests == []


async def test_too_big_is_refused_before_meshpic(api, mock):
    big = PNG + b"\x00" * (meshpic.MAX_IMAGE_BYTES)
    resp = await _upload(api, data=big)
    assert resp.status_code == 413
    assert mock.requests == []


async def test_too_big_stream_without_length_is_cut_off(api, mock):
    async def chunks():
        yield PNG
        for _ in range(11):
            yield b"\x00" * (1024 * 1024)

    resp = await api.post(
        "/api/othex/meshpic/upload", content=chunks(), headers={"content-type": "image/png"}
    )
    assert resp.status_code == 413
    assert mock.requests == []


async def test_exactly_at_cap_is_allowed(api, mock):
    data = PNG + b"\x00" * (meshpic.MAX_IMAGE_BYTES - len(PNG))
    resp = await _upload(api, data=data)
    assert resp.status_code == 200, resp.text


async def test_local_hourly_cap(api, mock, monkeypatch):
    monkeypatch.setattr(meshpic, "UPLOADS_PER_HOUR", 2)
    assert (await _upload(api)).status_code == 200
    assert (await _upload(api)).status_code == 200
    resp = await _upload(api)
    assert resp.status_code == 429
    assert sum(1 for r in mock.requests if r.method == "POST") == 2


# --------------------------------------------------------------------- errors


@pytest.mark.parametrize(
    ("core", "ours"),
    [
        (httpx.Response(429, text="Too many uploads"), 429),
        (httpx.Response(413, text="too large"), 413),
        (httpx.Response(400, json={"error": "Invalid file type."}), 415),
        (httpx.Response(500, text="oops"), 502),
        (httpx.Response(503, text="down"), 502),
        (httpx.Response(302, headers={"location": "https://evil.example/"}), 502),
        (httpx.Response(201, text="not json"), 502),
        (httpx.Response(201, json={"short_id": "../../x"}), 502),
        (httpx.Response(201, json={"short_id": "a" * 40}), 502),
        (httpx.Response(201, json=["x"]), 502),
    ],
)
async def test_upload_error_mapping(api, mock, core, ours):
    real = mock.handler

    def handler(request):
        if request.method == "POST" and request.url.path == "/upload":
            return core
        return real(request)

    meshpic._transport = httpx.MockTransport(handler)
    resp = await _upload(api)
    assert resp.status_code == ours
    assert "detail" in resp.json()


async def test_redirect_is_not_followed(api, mock):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if request.url.path == "/":
            return httpx.Response(302, headers={"location": "https://169.254.169.254/latest"})
        return httpx.Response(200)

    meshpic._transport = httpx.MockTransport(handler)
    resp = await _upload(api)
    assert resp.status_code == 502
    assert all(u.startswith("https://meshpic.org/") for u in seen)


async def test_offline_maps_to_504(api, mock):
    def handler(request):
        raise httpx.ConnectError("no route")

    meshpic._transport = httpx.MockTransport(handler)
    resp = await _upload(api)
    assert resp.status_code == 504
    assert resp.json()["detail"] == "Could not reach meshpic.org. Try again later."


async def test_timeout_maps_to_504(api, mock):
    def handler(request):
        raise httpx.ReadTimeout("slow")

    meshpic._transport = httpx.MockTransport(handler)
    resp = await _upload(api)
    assert resp.status_code == 504


async def test_overall_deadline(api, mock, monkeypatch):
    import asyncio

    async def handler(request):
        await asyncio.sleep(5)
        return httpx.Response(200)

    monkeypatch.setattr(meshpic, "UPLOAD_DEADLINE_SECONDS", 0.2)
    meshpic._transport = httpx.MockTransport(handler)
    resp = await _upload(api)
    assert resp.status_code == 504


async def test_huge_answer_is_cut_off(api, mock):
    real = mock.handler

    def handler(request):
        if request.url.path == "/":
            return httpx.Response(200, content=b"x" * (meshpic.MAX_ANSWER_BYTES + 10))
        return real(request)

    meshpic._transport = httpx.MockTransport(handler)
    resp = await _upload(api)
    assert resp.status_code == 502


async def test_page_without_csrf_says_meshpic_changed(api, mock):
    def handler(request):
        return httpx.Response(
            200, text="<html>new site</html>", headers={"set-cookie": "meshpic_session=abc; Path=/"}
        )

    meshpic._transport = httpx.MockTransport(handler)
    resp = await _upload(api)
    assert resp.status_code == 502
    assert "changed" in resp.json()["detail"]


async def test_stale_csrf_is_renewed_once(api, mock):
    assert (await _upload(api)).status_code == 200
    mock.expire_csrf_once = True
    resp = await _upload(api)
    assert resp.status_code == 200, resp.text
    assert sum(1 for r in mock.requests if r.method == "GET" and r.url.path == "/") == 2


async def test_refused_twice_gives_up(api, mock):
    real = mock.handler

    posts = []

    def handler(request):
        if request.url.path == "/upload":
            posts.append(request)
            return httpx.Response(403, text="Forbidden")
        return real(request)

    meshpic._transport = httpx.MockTransport(handler)
    resp = await _upload(api)
    assert resp.status_code == 502
    assert len(posts) == 2


# --------------------------------------------------------------------- list + delete


async def test_list_without_session_does_not_call_meshpic(api, mock):
    resp = await api.get("/api/othex/meshpic/uploads")
    assert resp.status_code == 200
    assert resp.json()["uploads"] == []
    assert mock.requests == []


async def test_list_and_delete(api, mock):
    first = (await _upload(api, hours=1)).json()
    second = (await _upload(api)).json()
    listed = (await api.get("/api/othex/meshpic/uploads")).json()["uploads"]
    assert {u["short_id"] for u in listed} == {first["short_id"], second["short_id"]}
    one = next(u for u in listed if u["short_id"] == first["short_id"])
    assert one["retention_hours"] == 1
    assert one["link"] == first["link"]
    assert one["expires_at"].endswith("Z")

    resp = await api.delete(f"/api/othex/meshpic/uploads/{first['short_id']}")
    assert resp.status_code == 200 and resp.json()["deleted"] is True
    assert first["short_id"] not in mock.uploads
    # Not found on meshpic: gone, but never reported as deleted.
    again = await api.delete(f"/api/othex/meshpic/uploads/{first['short_id']}")
    assert again.status_code == 200
    assert again.json() == {"deleted": False, "gone": True}


@pytest.mark.parametrize("bad", ["..", "a.b", "a%2Fb", "x" * 40, "ab-c"])
async def test_delete_rejects_bad_ids(api, mock, bad):
    await _upload(api)
    before = len(mock.requests)
    resp = await api.delete(f"/api/othex/meshpic/uploads/{bad}")
    assert resp.status_code in (404, 405, 422)
    assert len(mock.requests) == before


async def test_list_drops_bad_items(api, mock):
    await _upload(api)
    real = mock.handler

    def handler(request):
        if request.url.path == "/_ui/my-images" and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "images": [
                        {"short_id": "ok1", "expires_at": "2026-12-21T00:00:00+00:00"},
                        {"short_id": "<img src=x>", "expires_at": "x"},
                        "junk",
                        {"short_id": "ok2", "expires_at": "not a date", "view_count": "lots"},
                    ]
                },
            )
        return real(request)

    meshpic._transport = httpx.MockTransport(handler)
    listed = (await api.get("/api/othex/meshpic/uploads")).json()["uploads"]
    assert [u["short_id"] for u in listed] == ["ok1", "ok2"]
    assert listed[1]["expires_at"] is None and listed[1]["view_count"] is None


# --------------------------------------------------------------------- cookie file


async def test_cookie_file_is_private_and_tracks_rotation(api, mock, tmp_path):
    await _upload(api)
    path = Path(os.environ["MESHCORE_OTHEX_MESHPIC_STATE"])
    if sys.platform != "win32":  # Windows has no Unix file modes
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    saved = json.loads(path.read_text())["cookie"]
    # The mock rotates the session on upload; the newest one is kept.
    assert saved in mock.sessions
    assert not (path.parent / (path.name + ".tmp")).exists()


async def test_cookie_survives_restart(api, mock):
    first = (await _upload(api)).json()
    meshpic.reset_for_tests()  # like a service restart
    listed = (await api.get("/api/othex/meshpic/uploads")).json()["uploads"]
    assert [u["short_id"] for u in listed] == [first["short_id"]]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no Unix file modes")
async def test_loose_cookie_file_mode_is_fixed(mock, tmp_path):
    path = Path(os.environ["MESHCORE_OTHEX_MESHPIC_STATE"])
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"cookie": "abc.def"}))
    os.chmod(path, 0o644)
    assert meshpic._load_cookie() == "abc.def"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


async def test_bad_cookie_values_are_ignored(mock):
    path = Path(os.environ["MESHCORE_OTHEX_MESHPIC_STATE"])
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"cookie": "abc\r\nX-Evil: 1"}))
    os.chmod(path, 0o600)
    assert meshpic._load_cookie() is None


def test_state_path_default_is_outside_repo(monkeypatch):
    monkeypatch.delenv("MESHCORE_OTHEX_MESHPIC_STATE", raising=False)
    path = meshpic.state_path()
    assert path == Path.home() / ".config" / "othex-mesh" / "meshpic-session.json"
    repo = Path(__file__).resolve().parents[2]
    assert repo not in path.parents


# --------------------------------------------------------------------- logs


async def test_logs_never_hold_image_bytes_cookie_or_token(api, mock, caplog):
    caplog.set_level(logging.DEBUG)
    await _upload(api, hours=6)
    real = mock.handler
    meshpic._transport = httpx.MockTransport(
        lambda r: httpx.Response(500, text="x") if r.url.path == "/upload" else real(r)
    )
    await _upload(api, data=JPEG, ctype="image/jpeg")
    meshpic._transport = httpx.MockTransport(
        lambda r: (_ for _ in ()).throw(httpx.ConnectError("x"))
    )
    await _upload(api)

    text = "\n".join(
        rec.getMessage() + repr(rec.args) + str(rec.exc_info or "") for rec in caplog.records
    )
    assert "SECRET-PIXELS" not in text
    assert "\\x89PNG" not in text and "PNG\\r\\n" not in text
    for cookie, csrf in mock.sessions.items():
        assert cookie not in text
        assert csrf not in text
    assert any("bytes" in rec.getMessage() for rec in caplog.records)


def test_only_meshpic_origin_is_used():
    assert meshpic.BASE_URL == "https://meshpic.org"
    assert meshpic.link_for("abc") == "https://meshpic.org/abc"


async def test_send_refuses_odd_paths(mock):
    for bad in ["//evil.example/x", "http://evil.example/", "\\evil", "relative"]:
        with pytest.raises(meshpic.MeshpicError):
            await meshpic._send("GET", bad, headers={})
    assert mock.requests == []


# --------------------------------------------------------------------- edge cases


@pytest.mark.parametrize(
    ("data", "ctype"),
    [
        (_jpeg(b"\xff\xe1\x00\x10Exif\x00\x00GPS-HERE"), "image/jpeg"),
        (_jpeg(b"\xff\xfe\x00\x08note"), "image/jpeg"),
        (b"\xff\xd8\xff\xe0\x00\x10NOTJFIF\x00\x00\x00\x00\x00\x00\x00\x00\x00", "image/jpeg"),
        (_png(_png_chunk(b"tEXt", b"Location\x00Home")), "image/png"),
        (_png(_png_chunk(b"eXIf", b"MM\x00*")), "image/png"),
        (_webp(_webp_chunk(b"VP8 ", b"\x00" * 8), _webp_chunk(b"EXIF", b"GPS")), "image/webp"),
        (_webp(_webp_chunk(b"VP8X", b"\x08" + b"\x00" * 9)), "image/webp"),
        (_gif(b"\x21\xfe\x05hello\x00", GIF_FRAME), "image/gif"),
        (_gif(b"\x21\x01\x0c" + b"\x00" * 12 + b"\x04text\x00", GIF_FRAME), "image/gif"),
        (_gif(b"\x21\xff\x0bXMP DataXMP\x03abc\x00", GIF_FRAME), "image/gif"),
        (_gif(b"\x21\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x04home\x00", GIF_FRAME), "image/gif"),
    ],
)
async def test_images_with_metadata_are_refused_before_meshpic(api, mock, data, ctype):
    resp = await _upload(api, data=data, ctype=ctype)
    assert resp.status_code == 415, resp.text
    assert "hidden details" in resp.json()["detail"]
    assert mock.requests == []


def test_clean_images_pass_the_metadata_check():
    assert not meshpic.has_metadata(PNG, "image/png")
    assert not meshpic.has_metadata(JPEG, "image/jpeg")
    assert not meshpic.has_metadata(GIF, "image/gif")
    assert not meshpic.has_metadata(WEBP, "image/webp")
    assert meshpic.has_metadata(b"\xff\xd8\xff", "image/jpeg")  # cannot walk it: refuse
    assert meshpic.has_metadata(PNG, "image/svg+xml")


def _patch_answer(mock, answer):
    real = mock.handler

    async def handler(request):
        if request.method == "PATCH":
            real(request)
            return answer() if callable(answer) else answer
        return real(request)

    meshpic._transport = httpx.MockTransport(handler)


async def test_retention_kept_at_default_is_not_reported_as_applied(api, mock):
    from datetime import UTC, datetime, timedelta

    later = (datetime.now(UTC) + timedelta(hours=24)).isoformat()
    real = mock.handler

    def handler(request):
        if request.method == "PATCH":
            return httpx.Response(200, json={"expires_at": later})  # ignored the change
        if request.method == "GET" and request.url.path == "/_ui/my-images":
            return real(request)
        return real(request)

    meshpic._transport = httpx.MockTransport(handler)
    resp = await _upload(api, hours=1)
    assert resp.status_code == 200
    assert resp.json()["retention_applied"] is False


async def test_retention_with_empty_answer_is_checked_in_the_list(api, mock):
    _patch_answer(mock, httpx.Response(204))
    resp = await _upload(api, hours=6)
    assert resp.status_code == 200
    assert resp.json()["retention_applied"] is True
    assert [r for r in mock.requests if r.url.path == "/_ui/my-images"]


async def test_retention_with_garbled_answer_keeps_the_upload(api, mock):
    _patch_answer(mock, lambda: httpx.Response(200, text="<html>oops"))
    resp = await _upload(api, hours=1)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["short_id"] in mock.uploads and body["link"]


async def test_slow_retention_keeps_the_upload(api, mock, monkeypatch):
    import asyncio

    real = mock.handler

    async def handler(request):
        if request.method == "PATCH":
            await asyncio.sleep(5)
        return real(request)

    monkeypatch.setattr(meshpic, "RETENTION_DEADLINE_SECONDS", 0.2)
    meshpic._transport = httpx.MockTransport(handler)
    resp = await _upload(api, hours=1)
    assert resp.status_code == 200
    assert resp.json()["retention_applied"] is False


async def _stream(data: bytes, size: int = 4096):
    for i in range(0, len(data), size):
        yield data[i : i + size]


async def test_packed_answers_are_unpacked_within_the_cap(api, mock):
    import gzip

    real = mock.handler

    def handler(request):
        resp = real(request)
        if request.method == "POST":
            packed = gzip.compress(resp.content)
            return httpx.Response(
                resp.status_code,
                content=_stream(packed),
                headers={
                    "content-encoding": "gzip",
                    "content-type": "application/json",
                    **(
                        {"set-cookie": resp.headers["set-cookie"]}
                        if "set-cookie" in resp.headers
                        else {}
                    ),
                },
            )
        return resp

    meshpic._transport = httpx.MockTransport(handler)
    resp = await _upload(api)
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("coding", ["gzip", "br"])
async def test_packed_bomb_or_unknown_packing_is_refused(api, mock, coding):
    import gzip

    bomb = gzip.compress(b"\x00" * (8 * 1024 * 1024))
    meshpic._transport = httpx.MockTransport(
        lambda r: httpx.Response(200, content=_stream(bomb), headers={"content-encoding": coding})
    )
    resp = await _upload(api)
    assert resp.status_code == 502


async def test_extra_uploads_are_turned_away_before_reading(api, mock, monkeypatch):
    monkeypatch.setattr(meshpic._session, "uploads_waiting", meshpic.MAX_UPLOADS_WAITING)
    resp = await _upload(api)
    assert resp.status_code == 429
    assert mock.requests == []


async def test_waiting_for_the_lock_is_under_the_deadline(api, mock, monkeypatch):
    monkeypatch.setattr(meshpic, "CALL_DEADLINE_SECONDS", 0.2)
    async with meshpic._session.lock:
        resp = await api.get("/api/othex/meshpic/uploads")
    assert resp.status_code == 504


async def test_list_says_when_it_is_cut_short(api, mock, monkeypatch):
    await _upload(api)
    await _upload(api)
    monkeypatch.setattr(meshpic, "MAX_LISTED", 1)
    body = (await api.get("/api/othex/meshpic/uploads")).json()
    assert len(body["uploads"]) == 1 and body["truncated"] is True


async def test_transport_debug_log_never_shows_the_cookie(mock, monkeypatch, caplog):
    """A real HTTP round trip (local socket) with logging at DEBUG: no Set-Cookie in logs."""
    import asyncio

    secret = "SECRETCOOKIE" + "x" * 20
    page = b'<html><head><meta name="csrf-token" content="tok1234567890abcdef"></head></html>'

    async def serve(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n"
            + f"Set-Cookie: meshpic_session={secret}; Path=/\r\n".encode()
            + f"Content-Length: {len(page)}\r\nConnection: close\r\n\r\n".encode()
            + page
        )
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setattr(meshpic, "BASE_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setattr(meshpic, "_transport", None)
    caplog.set_level(logging.DEBUG)
    logging.getLogger("httpcore").setLevel(logging.NOTSET)
    try:
        async with server:
            assert await meshpic._csrf() == "tok1234567890abcdef"
    finally:
        server.close()
    assert meshpic._current_cookie() == secret
    text = "\n".join(rec.getMessage() for rec in caplog.records)
    assert secret not in text
    assert not logging.getLogger("httpcore.http11").isEnabledFor(logging.DEBUG)
