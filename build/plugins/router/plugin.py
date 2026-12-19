"""Playerok OS — плагин «Режим роутера» (статус)."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from fastapi import APIRouter

MODE_FILE = Path("/run/playerok-router/mode")
router = APIRouter()


def _active(name: str) -> str:
    try:
        p = subprocess.run(["systemctl", "is-active", name],
                           capture_output=True, text=True, timeout=8)
        return (p.stdout or p.stderr).strip() or "unknown"
    except Exception as exc:  # noqa: BLE001
        return f"n/a: {exc}"


@router.get("/status")
def status():
    return {"mode": MODE_FILE.exists(), "service": _active("playerok-router")}


def register(app, ctx):
    app.include_router(router, prefix=ctx.prefix, tags=["router"])
