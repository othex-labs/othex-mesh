"""Othex API: status for the UI (read-only flag, blocked commands)."""

from __future__ import annotations

from fastapi import APIRouter

from app.othex import radioinfo as _radioinfo
from app.othex import readonly
from app.services.radio_runtime import radio_runtime

router = APIRouter(prefix="/othex", tags=["othex"])


@router.get("/status")
async def othex_status() -> dict:
    return {
        "read_only": readonly.enabled(),
        "protect_radio": readonly.protect_enabled(),
        "blocked_commands": readonly.blocked_log(),
        # why queued messages stay on the radio until the next connect (or null)
        "queue_held": getattr(radio_runtime, "othex_queue_halted", None),
        # what the server does on its own for the main radio in this mode
        "scheduler": _radioinfo.scheduler_caps(),
    }


# Othex network views: message paths, who-hears-whom graph, nodes, analyzer proxy.
from app.othex import analyzer as _analyzer  # noqa: E402
from app.othex import chanradio as _chanradio  # noqa: E402
from app.othex import paths as _paths  # noqa: E402

router.include_router(_paths.router)
router.include_router(_analyzer.router)
# Othex 1.1.7: analyzer lookups after our own channel sends ("mesh heard" badge).
from app.othex import meshheard as _meshheard  # noqa: E402

router.include_router(_meshheard.router)
router.include_router(_chanradio.router)  # Othex: put on / clear from radio
router.include_router(_radioinfo.router)  # Othex: radio summary, backup, key reveal

# Othex: the radio's auto-add settings (read, and the operator's confirmed save).
from app.othex import autoadd as _autoadd  # noqa: E402

router.include_router(_autoadd.router)

# Othex: the radio controls for each extra radio.
from app.othex import radio_controls as _radio_controls  # noqa: E402

router.include_router(_radio_controls.router)

# Othex 1.1: node favorites and private notes (app database only).
from app.othex import nodemeta as _nodemeta  # noqa: E402

router.include_router(_nodemeta.router)

# Othex alerts: per-device push rules and a test alert.
from app.othex import push_alerts as _push_alerts  # noqa: E402

router.include_router(_push_alerts.router)

# Othex images: paste an image, get a short meshpic.org link (upload proxy).
from app.othex import meshpic as _meshpic  # noqa: E402

router.include_router(_meshpic.router)

# Othex: Settings > Database shows what a cleanup would remove before it runs.
from app.othex import dbmaint as _dbmaint  # noqa: E402

router.include_router(_dbmaint.router)

# Othex 1.1: last-message previews for the chat list.
from app.othex import chatlist as _chatlist  # noqa: E402

router.include_router(_chatlist.router)

# Othex 1.2.0: mesh stats (retention setting) and the read-only stats views.
from app.othex import meshobs as _meshobs  # noqa: E402

router.include_router(_meshobs.router)
from app.othex import meshstats as _meshstats  # noqa: E402

router.include_router(_meshstats.router)
