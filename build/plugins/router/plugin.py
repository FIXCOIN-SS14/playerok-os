"""Playerok OS — плагин «Режим роутера» (статус)."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from fastapi import APIRouter

sys.path.insert(0, "/opt/playerok-hub")
try:
    import platform_info as plat
except Exception:  # noqa: BLE001
    plat = None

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
    capable = bool(plat.router_capable()) if plat else False
    return {
        "mode": MODE_FILE.exists(),
        "service": _active("playerok-router"),
        "capable": capable,
        "wifi_iface": plat.wifi_iface() if plat else "",
        "eth_iface": plat.ethernet_iface() if plat else "",
        "reason": "" if capable else "нужны Wi-Fi адаптер и отдельный Ethernet",
    }


def register(app, ctx):
    app.include_router(router, prefix=ctx.prefix, tags=["router"])
