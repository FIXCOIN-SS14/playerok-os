"""Playerok OS — плагин «Telegram-сторож».

Настройки хранятся в /etc/playerok-watchdog/config.json (600).
Служба playerok-watchdog запускается только после того, как конфиг создан.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import urllib.request
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

CONF_DIR = Path("/etc/playerok-watchdog")
CONF = CONF_DIR / "config.json"
SERVICE = "playerok-watchdog.service"
TOKEN_RE = re.compile(r"^\d{6,12}:[A-Za-z0-9_-]{25,}$")
router = APIRouter()

DEFAULTS = {
    "bot_token": "",
    "admin_chat_id": 0,
    "api_base": "https://api.telegram.org",
    "service": "playerok-universal",
    "check_interval": 30,
    "fails_before_alert": 2,
    "auto_restart": True,
    "max_auto_restarts_per_hour": 3,
    "temp_alert_c": 75,
    "disk_alert_free_pct": 10,
    "ram_alert_free_mb": 60,
    "alert_cooldown_min": 60,
    "log_watch": True,
    "daily_report_hour": 9,
}


def _run(args, timeout=25):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()
    except Exception as exc:  # noqa: BLE001
        return 1, "", str(exc)


def _read() -> dict:
    try:
        data = json.loads(CONF.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(data: dict) -> None:
    CONF_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(CONF_DIR, 0o700)
    except OSError:
        pass
    tmp = CONF.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, CONF)


def _api_base(value: str) -> str:
    value = (value or "").strip().rstrip("/")
    if not value:
        return DEFAULTS["api_base"]
    if not value.startswith(("http://", "https://")):
        value = "https://" + value
    return value


def _state() -> str:
    rc, out, _ = _run(["systemctl", "is-active", SERVICE])
    return out or "unknown"


@router.get("/status")
def status():
    cfg = _read()
    token = str(cfg.get("bot_token") or "")
    return {
        "configured": bool(token) and bool(cfg.get("admin_chat_id")),
        "service": _state(),
        "token_tail": token[-4:] if token else "",
        "admin_chat_id": cfg.get("admin_chat_id") or 0,
        "api_base": cfg.get("api_base") or DEFAULTS["api_base"],
    }


@router.post("/config")
async def save_config(request: Request):
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="bad request") from None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="bad request")
    token = str(body.get("bot_token") or "").strip()
    if token and not TOKEN_RE.match(token):
        raise HTTPException(status_code=400, detail="Неверный формат токена Telegram")
    try:
        chat_id = int(body.get("admin_chat_id") or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="admin_chat_id должен быть числом") from None
    cfg = {**DEFAULTS, **_read()}
    if token:
        cfg["bot_token"] = token
    if chat_id:
        cfg["admin_chat_id"] = chat_id
    cfg["api_base"] = _api_base(str(body.get("api_base") or cfg.get("api_base") or ""))
    if not cfg.get("bot_token") or not cfg.get("admin_chat_id"):
        raise HTTPException(status_code=400, detail="Нужны токен бота и admin_chat_id")
    _write(cfg)
    _run(["systemctl", "start", SERVICE], 30)
    _run(["systemctl", "restart", SERVICE], 30)
    return {"ok": True, "configured": True, "service": _state()}


@router.post("/discover")
async def discover(request: Request):
    """Найти chat_id по последнему сообщению боту."""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    cfg = _read()
    token = str((body or {}).get("bot_token") or cfg.get("bot_token") or "").strip()
    if not TOKEN_RE.match(token):
        raise HTTPException(status_code=400, detail="Сначала укажите токен бота")
    api = _api_base(str((body or {}).get("api_base") or cfg.get("api_base") or ""))
    url = f"{api}/bot{token}/getUpdates?limit=30&timeout=0"
    try:
        with urllib.request.urlopen(url, timeout=15) as resp:
            data = json.load(resp)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"Telegram недоступен: {exc}") from None
    if not data.get("ok"):
        raise HTTPException(status_code=400, detail=data.get("description") or "ошибка Telegram")
    found = []
    for item in data.get("result", []):
        msg = item.get("message") or item.get("edited_message") or {}
        chat = msg.get("chat") or {}
        cid = chat.get("id")
        if cid and cid not in [x["id"] for x in found]:
            found.append({"id": cid, "name": chat.get("first_name") or chat.get("username") or ""})
    return {"ok": True, "chats": found}


@router.post("/restart")
def restart():
    rc, out, err = _run(["systemctl", "restart", SERVICE], 30)
    return {"ok": rc == 0, "detail": err or out, "service": _state()}


def register(app, ctx):
    app.include_router(router, prefix=ctx.prefix, tags=["watchdog"])
