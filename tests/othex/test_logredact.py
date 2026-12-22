"""Access log redaction: channel keys and secrets never reach the log."""

from __future__ import annotations

import io
import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from uvicorn.logging import AccessFormatter

from app.othex import logredact

KEY = "8B3387E9C5CDEA6AC9E5EDBAA115CD72"


def _access_record(path: str) -> logging.LogRecord:
    # The exact shape uvicorn's HTTP protocols log for each request.
    return logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='%s - "%s %s HTTP/%s" %d',
        args=("10.0.0.5:51234", "GET", path, "1.1", 200),
        exc_info=None,
    )


def _format(record: logging.LogRecord) -> str:
    return AccessFormatter(fmt='%(client_addr)s - "%(request_line)s" %(status_code)s').format(
        record
    )


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (f"/api/messages/channel/{KEY}", "/api/messages/channel/<redacted>"),
        (f"/api/channels/{KEY.lower()}/read?limit=50", "/api/channels/<redacted>/read?limit=50"),
        ("/api/thing?key=hunter2&x=1", "/api/thing?key=<redacted>&x=1"),
        ("/api/thing?a=1&secret=abc%20def", "/api/thing?a=1&secret=<redacted>"),
        ("/api/thing?channel_key=abc", "/api/thing?channel_key=<redacted>"),
        ("/api/othex/hook?Secret=XYZ", "/api/othex/hook?Secret=<redacted>"),
        # 64-hex public keys too
        ("/api/contacts/" + "ab" * 32, "/api/contacts/<redacted>"),
    ],
)
def test_sample_access_record_is_redacted(path, expected):
    record = _access_record(path)
    assert logredact.AccessLogRedactor().filter(record) is True
    line = _format(record)
    assert line == f'10.0.0.5:51234 - "GET {expected} HTTP/1.1" 200 OK'
    assert KEY not in line and KEY.lower() not in line


@pytest.mark.parametrize(
    "path",
    [
        "/api/messages?limit=50&offset=100",
        "/api/contacts/ab12cd34",  # short prefixes stay readable
        "/assets/index-3f9a1c2b.js",
        "/api/thing?monkey_business=1",
        "/api/thing?keyboard=1",
    ],
)
def test_ordinary_paths_are_untouched(path):
    record = _access_record(path)
    logredact.AccessLogRedactor().filter(record)
    assert path in _format(record)


def test_preformatted_line_without_args_is_redacted():
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1, f"GET /x/{KEY}", None, None
    )
    logredact.AccessLogRedactor().filter(record)
    assert record.getMessage() == "GET /x/<redacted>"


def test_install_is_idempotent_and_reaches_every_handler():
    name = "othex.test.access"
    logger = logging.getLogger(name)
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(AccessFormatter(fmt='"%(request_line)s" %(status_code)s'))
    logger.addHandler(handler)
    logger.propagate = False
    logger.setLevel(logging.INFO)
    try:
        first = logredact.install(name)
        assert logredact.install(name) is first
        assert sum(isinstance(f, logredact.AccessLogRedactor) for f in logger.filters) == 1
        logger.info('%s - "%s %s HTTP/%s" %d', "1.2.3.4:5", "GET", f"/c/{KEY}?key=k", "1.1", 200)
        assert stream.getvalue().strip() == '"GET /c/<redacted>?key=<redacted> HTTP/1.1" 200 OK'
    finally:
        logger.removeHandler(handler)
        for f in list(logger.filters):
            logger.removeFilter(f)


def test_app_startup_installs_the_filter():
    from app.othex import hooks

    access = logging.getLogger(logredact.ACCESS_LOGGER)
    for f in list(access.filters):
        if isinstance(f, logredact.AccessLogRedactor):
            access.removeFilter(f)

    app = FastAPI()
    hooks._install_access_log_redaction(app)
    assert any(isinstance(f, logredact.AccessLogRedactor) for f in access.filters)

    # Removed again (as if logging were reconfigured): startup puts it back.
    for f in list(access.filters):
        if isinstance(f, logredact.AccessLogRedactor):
            access.removeFilter(f)
    with TestClient(app):
        assert any(isinstance(f, logredact.AccessLogRedactor) for f in access.filters)


def test_main_app_has_the_filter():
    import app.main  # noqa: F401  (installs the Othex hooks)

    access = logging.getLogger(logredact.ACCESS_LOGGER)
    assert any(isinstance(f, logredact.AccessLogRedactor) for f in access.filters)


@pytest.mark.parametrize(
    ("path", "logged"),
    [
        ("/api/messages?limit=50&q=blue%20boat&offset=0", "?limit=50&q=<redacted>&offset=0"),
        ("/api/messages?q=blue+boat", "?q=<redacted>"),
        ("/api/messages?Q=blue", "?Q=<redacted>"),
        ("/api/messages?%71=blue", "?%71=<redacted>"),
        ("/api/messages?q=red;blue&limit=5", "?q=<redacted>&limit=5"),
        ("/api/messages?limit=5;q=blue", "?limit=5;q=<redacted>"),
        ('/api/messages?q=red"blue', "?q=<redacted>"),
        ("/api/messages?q=red?blue", "?q=<redacted>"),
        ("/api/messages?q=?blue&limit=5", "?q=<redacted>&limit=5"),
        ("/api/messages?limit=5?q=blue", "?limit=5?q=<redacted>"),
        ("/api/messages??q=blue", "??q=<redacted>"),
        ("/api/othex/analyzer/nodes?search=blue", "?search=<redacted>"),
        ("/api/contacts/analytics?name=blue", "?name=<redacted>"),
    ],
)
def test_what_somebody_searched_for_is_not_logged(path, logged):
    assert logredact.redact(path) == path.split("?")[0] + logged
    line = f'"GET {path} HTTP/1.1" 200'  # and in a finished line, with nothing else gone
    assert logredact.redact(line) == f'"GET {path.split("?")[0]}{logged} HTTP/1.1" 200'
    assert logredact.redact(f'"{path}" 200') == f'"{path.split("?")[0]}{logged}" 200'


# Query values that are no words of a person: a kind out of a fixed list, a number list, an
# id made by this app, or a key (long hex, which is redacted wherever it stands)
FIXED = {"type", "kind", "ids", "device", "channel", "contact"}


def test_every_text_a_request_line_can_carry_is_covered():
    """A new route with a free-text query value has to be redacted, or listed above."""
    from app.main import app

    words = set()
    for methods in app.openapi()["paths"].values():
        for route in methods.values():
            for p in route.get("parameters", []):
                kinds = p["schema"].get("anyOf", [p["schema"]])
                if p["in"] == "query" and any(k.get("type") == "string" for k in kinds):
                    words.add(p["name"])
    assert {"q", "search", "name"} <= words
    kept = {w for w in words if "blue" in logredact.redact(f"/api/x?{w}=blue")}
    assert kept - FIXED == set()


def test_the_support_snapshot_has_no_search_words():
    """The request line as uvicorn writes it, in both places it goes to."""
    import app.main  # noqa: F401  (sets the logging up)
    from app import config

    logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/%s" %d',
        *("127.0.0.1:5", "GET", "/api/messages?limit=5&q=blue%20boat", "1.1", 200),
    )
    lines = "\n".join(config.get_recent_log_lines())
    assert "/api/messages?limit=5&q=<redacted>" in lines
    assert "blue" not in lines
