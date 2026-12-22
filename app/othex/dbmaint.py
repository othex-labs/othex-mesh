"""Othex: what a database cleanup would remove, before it runs.

Settings > Database shows this preview (how many packets, from when to when)
in its confirm step. Read-only: nothing is deleted here and nothing touches
the radio. The cleanup itself stays the core POST /api/packets/maintenance,
which now refuses to start a second run while one is going.
"""

from __future__ import annotations

import time

from fastapi import APIRouter, Query

from app.database import db
from app.othex import meshobs

router = APIRouter(tags=["othex"])

MAX_DAYS = 3650


def _span(row) -> dict:
    count = int(row["n"] or 0) if row else 0
    return {
        "count": count,
        "oldest": row["oldest"] if count else None,
        "newest": row["newest"] if count else None,
    }


@router.get("/maintenance/preview")
async def maintenance_preview(days: int = Query(14, ge=1, le=MAX_DAYS)) -> dict:
    """Counts and date ranges for the two cleanups in Settings > Database."""
    cutoff = int(time.time()) - days * 86400
    async with db.readonly() as conn:
        async with conn.execute(
            "SELECT COUNT(*) AS n, MIN(timestamp) AS oldest, MAX(timestamp) AS newest "
            "FROM raw_packets WHERE message_id IS NULL AND timestamp < ?",
            (cutoff,),
        ) as cursor:
            undecrypted = await cursor.fetchone()
        async with conn.execute(
            "SELECT COUNT(*) AS n, MIN(timestamp) AS oldest, MAX(timestamp) AS newest "
            "FROM raw_packets WHERE message_id IS NOT NULL"
        ) as cursor:
            linked = await cursor.fetchone()
        stats = await meshobs.retention_spans(conn)
    return {
        "days": days,
        "cutoff": cutoff,
        "undecrypted": _span(undecrypted),
        "linked": _span(linked),
        # Othex 1.2.0: the mesh stats tables and how long each is kept (pruned hourly)
        "stats": stats,
    }
