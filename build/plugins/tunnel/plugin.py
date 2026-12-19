"""Playerok OS — плагин «Внешний адрес»."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from fastapi import APIRouter

TUNNEL_FILE = Path(os.environ.get("PLAYEROK_TUNNEL_FILE", "/etc/playerok-tunnel.url"))
SERVICES = ["playerok-cloudflared.service", "playerok-tunnel-guard.timer"]
router = APIRouter()


def service_state(name: str) -> str:
    try:
        p = subprocess.run(["systemctl", "is-active", name],
                           capture_output=True, text=True, timeout=8)
        return (p.stdout or p.stderr).strip() or "unknown"
    except Exception as exc:  # noqa: BLE001
        return f"n/a: {exc}"


@router.get("/status")
def status():
    try:
        url = TUNNEL_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        url = ""
    return {"url": url, "services": {s: service_state(s) for s in SERVICES}}


@router.post("/restart")
def restart():
    p = subprocess.run(["systemctl", "restart", "playerok-cloudflared"],
                       capture_output=True, text=True, timeout=30)
    return {"ok": p.returncode == 0,
            "detail": (p.stderr or p.stdout).strip()}


def register(app, ctx):
    app.include_router(router, prefix=ctx.prefix, tags=["tunnel"])
