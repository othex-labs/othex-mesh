"""Othex: web app manifest with the Othex name and near-black colors.

Registered from hooks.install(), which runs before the core frontend
routes, so this /site.webmanifest wins over the core app's without editing it.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.frontend_static import _resolve_request_base

APP_NAME = "Othex Mesh"
BACKGROUND = "#0c0c0e"


def build_manifest(base: str) -> dict:
    def icon(name: str, size: str, purpose: str) -> dict:
        return {"src": f"{base}{name}", "sizes": size, "type": "image/png", "purpose": purpose}

    return {
        "name": APP_NAME,
        "short_name": APP_NAME,
        "description": "MeshCore messages and radio, on your own server.",
        "id": base,
        "start_url": base,
        "scope": base,
        "display": "standalone",
        "display_override": ["window-controls-overlay", "standalone"],
        "theme_color": BACKGROUND,
        "background_color": BACKGROUND,
        "icons": [
            icon("favicon-96x96.png", "96x96", "any"),
            icon("apple-touch-icon.png", "180x180", "any"),
            icon("web-app-manifest-192x192.png", "192x192", "any"),
            icon("favicon-256x256.png", "256x256", "any"),
            icon("web-app-manifest-512x512.png", "512x512", "any"),
            # Full-bleed near-black with the glyph inside the safe zone
            icon("othex-maskable-192.png", "192x192", "maskable"),
            icon("othex-maskable-512.png", "512x512", "maskable"),
            {
                "src": f"{base}favicon.svg",
                "sizes": "any",
                "type": "image/svg+xml",
                "purpose": "any",
            },
        ],
    }


def install(app: FastAPI) -> None:
    @app.get("/site.webmanifest", include_in_schema=False)
    async def othex_webmanifest(request: Request):
        return JSONResponse(
            build_manifest(_resolve_request_base(request)),
            media_type="application/manifest+json",
            headers={"Cache-Control": "no-store"},
        )
