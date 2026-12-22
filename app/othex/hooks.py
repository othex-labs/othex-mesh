"""Single entry point that wires the Othex additions into the core app."""

from __future__ import annotations

import json
import re

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.othex import readonly

# API calls that would transmit on air or reconfigure the radio.
_TRANSMIT_ROUTES = [
    ("POST", r"^/api/messages/"),
    ("PATCH", r"^/api/radio/config$"),
    ("PUT", r"^/api/radio/private-key$"),
    ("POST", r"^/api/radio/(advertise|discover|discover-regions|trace|reboot)$"),
    ("POST", r"^/api/contacts/[^/]+/(trace|path-discovery|telemetry|command)$"),
    ("POST", r"^/api/contacts/[^/]+/(repeater|room)/"),
    # Othex radio page: the advert, the key replacement and the auto-add save
    # transmit or rewrite the radio; pause, resume, key reveal, the backup
    # export and the auto-add read only read or stop listening, so they stay
    # usable in listen-only mode.
    ("POST", r"^/api/othex/radio/(advertise|private-key/replace|autoadd)$"),
    ("POST", r"^/api/othex/radios/send/"),  # Othex multi-radio sends
    # Othex: the same controls for each extra radio
    ("POST", r"^/api/othex/radios/\d+/(advertise|reboot|autoadd)$"),
    ("PATCH", r"^/api/othex/radios/\d+/config$"),
    # Othex: the operator's own channel-slot write/clear (and its read-only plan)
    ("POST", r"^/api/othex/channels/[^/]+/(put-on-radio|clear-from-radio)(/plan)?$"),
    # Core handlers that change radio state and also write the database
    # first. Gated before the handler runs, so the archive never claims a
    # change the radio did not make (a deleted contact would come back).
    ("DELETE", r"^/api/contacts/[^/]+$"),
    ("POST", r"^/api/contacts/bulk-delete$"),
    ("POST", r"^/api/contacts/[^/]+/routing-override$"),
    ("POST", r"^/api/channels/[^/]+/(flood-scope-override|path-hash-mode-override)$"),
]
_COMPILED = [(m, re.compile(p)) for m, p in _TRANSMIT_ROUTES]

# Protected radio (writes on): routes that would change the radio's contacts,
# or its flood scope / path hash mode around channel sends.
_PROTECTED_ROUTES = [
    ("DELETE", r"^/api/contacts/[^/]+$"),
    ("POST", r"^/api/contacts/bulk-delete$"),
    ("POST", r"^/api/contacts/[^/]+/routing-override$"),
    ("POST", r"^/api/channels/[^/]+/(flood-scope-override|path-hash-mode-override)$"),
]
_PROTECTED_COMPILED = [(m, re.compile(p)) for m, p in _PROTECTED_ROUTES]
PROTECTED_DETAIL = (
    "The radio's own contacts, channels, flood scope and path hash mode are protected on the server "
    "(MESHCORE_OTHEX_PROTECT_RADIO). Change them on the radio, or turn protection off."
)


def is_protected_route(method: str, path: str) -> bool:
    return any(method == m and rx.search(path) for m, rx in _PROTECTED_COMPILED)


# Channel sends whose body may carry a per-send flood-scope override.
_SCOPED_SEND_ROUTES = re.compile(r"^/api/(messages/channel|othex/radios/send/channel)$")


def send_sets_flood_scope(method: str, path: str, body: bytes) -> bool:
    """True when a channel send asks for its own flood scope (a radio scope change)."""
    if method != "POST" or not _SCOPED_SEND_ROUTES.search(path):
        return False
    try:
        data = json.loads(body or b"{}")
    except ValueError:
        return False  # the core app answers 422 for bad JSON
    return isinstance(data, dict) and data.get("flood_scope_override") is not None


def app_path(scope: dict) -> str:
    """The request path inside this app (an ASGI root_path mount prefix removed)."""
    path = scope.get("path") or "/"
    root = (scope.get("root_path") or "").rstrip("/")
    if root and (path == root or path.startswith(root + "/")):
        path = path[len(root) :] or "/"
    return path


# PATCH /api/settings fields that reconfigure the radio (flood scope is pushed
# at once, the advert interval schedules transmits, the contact cap decides
# what is written to the radio). Other settings fields stay editable.
SETTINGS_PATH = "/api/settings"
RADIO_SETTINGS_FIELDS = ("flood_scope", "advert_interval", "max_radio_contacts")

READ_ONLY_DETAIL = (
    "The radio is connected read-only (listen only). "
    "Sending and radio changes are switched off on the server."
)


def is_transmit_route(method: str, path: str) -> bool:
    return any(method == m and rx.search(path) for m, rx in _COMPILED)


def settings_update_touches_radio(body: bytes) -> bool:
    """True when a settings PATCH body sets a radio-affecting field."""
    try:
        data = json.loads(body or b"{}")
    except ValueError:
        return False  # the core app answers 422 for bad JSON
    return isinstance(data, dict) and any(
        data.get(field) is not None for field in RADIO_SETTINGS_FIELDS
    )


async def othex_radio_gate(request, call_next):
    """409 for routes that would transmit (read-only) or change the radio's own lists."""
    path = app_path(request.scope)
    if readonly.enabled():
        blocked = is_transmit_route(request.method, path)
        if not blocked and request.method == "PATCH" and path.rstrip("/") == SETTINGS_PATH:
            blocked = settings_update_touches_radio(await request.body())
        if blocked:
            return JSONResponse(status_code=409, content={"detail": READ_ONLY_DETAIL})
    elif readonly.protect_enabled():
        blocked = is_protected_route(request.method, path)
        if not blocked and _SCOPED_SEND_ROUTES.search(path):
            blocked = send_sets_flood_scope(request.method, path, await request.body())
        if blocked:
            return JSONResponse(status_code=409, content={"detail": PROTECTED_DETAIL})
    return await call_next(request)


def install(app: FastAPI) -> None:
    readonly.install_command_guard()
    from app.othex import autoadd

    autoadd.install_reader()  # keep the max hops byte of the auto-add answer
    _install_access_log_redaction(app)
    app.middleware("http")(othex_radio_gate)

    from app.othex.router import router as othex_router

    app.include_router(othex_router, prefix="/api")
    from app.othex.radioinfo import install_connection_tracker  # Connection section

    install_connection_tracker()

    # Multi-radio profiles: routes + the extra-radio manager in the app lifespan.
    from app.othex import radios_api

    radios_api.install(app)

    # Delete our own sent messages from the archive (undo, purge after 24 h).
    from app.othex import msgdelete

    msgdelete.install(app)

    # Othex 1.2.0 mesh stats: capture, DM delivery, daily rollup and retention.
    from app.othex import meshobs

    meshobs.install(app)

    # Othex 1.2.0 watch: favorites that go quiet and come back (toast + opt-in push).
    from app.othex import meshwatch

    meshwatch.install(app)

    # Othex bot command center (ships disabled; never sends while read-only).
    from app.othex.bot import install as install_bot

    install_bot(app)

    from app.othex import auth, pwa

    pwa.install(app)
    # Keep auth last: its middleware must be the outermost layer.
    auth.install(app)


def _install_access_log_redaction(app: FastAPI) -> None:
    """Redact keys from the access log now and again at app startup.

    The second call covers a server that reconfigures logging after import.
    """
    from contextlib import asynccontextmanager

    from app.othex import logredact

    logredact.install()
    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan_with_redaction(a):
        logredact.install()
        async with inner(a) as state:
            yield state

    app.router.lifespan_context = lifespan_with_redaction  # pyright: ignore[reportAttributeAccessIssue]
