#!/usr/bin/env python3
"""Playerok OS — minimal web control panel (FastAPI).

Serves the dashboard, bot control, Wi-Fi management and a root PTY terminal.
Runs on the Raspberry Pi as root on port 80.
"""
import asyncio
import fcntl
import hashlib
import hmac
import json
import os
import pty
import re
import shutil
import signal
import socket
import struct
import subprocess
import termios
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

BASE = Path(__file__).resolve().parent
HUB_DIR = Path(os.environ.get("PLAYEROK_HUB_CFG", "/etc/playerok-hub"))
PASS_FILE = HUB_DIR / "pass"
SECRET_FILE = HUB_DIR / "secret"
BOT_DIR = Path("/root/playerokuniversal")
BOT_CONFIG = BOT_DIR / "bot_settings" / "config.json"
BOT_SERVICE = "playerokuniversal"
HOTSPOT_CON = "PlayerokOS"
HOTSPOT_SCRIPT = "/usr/local/bin/playerok-hotspot"

VERSION = "1.0"


# ── helpers ────────────────────────────────────────────────────────────────

def run(cmd, timeout=20, input_text=None):
    """Run a command, never raise. Returns (rc, stdout, stderr)."""
    try:
        p = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout,
            input=input_text, env={**os.environ, "LANG": "C.UTF-8"},
        )
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout: {' '.join(cmd)}"
    except FileNotFoundError:
        return 127, "", f"not found: {cmd[0]}"
    except Exception as exc:  # noqa: BLE001
        return 1, "", str(exc)


def read_file(path, default=""):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return default


def read_password() -> str:
    return read_file(PASS_FILE).strip()


def _secret() -> bytes:
    raw = read_file(SECRET_FILE).strip().encode()
    return raw or b"playerok-os-fallback-secret"


def session_token() -> str:
    return hmac.new(_secret(), b"playerok-hub-session", hashlib.sha256).hexdigest()


def cookie_ok(cookie: str | None) -> bool:
    return bool(cookie) and hmac.compare_digest(cookie, session_token())


def require_auth(request: Request) -> None:
    if not cookie_ok(request.cookies.get("pl_session")):
        raise HTTPException(status_code=401, detail="unauthorized")


def split_terse(line: str):
    """Split an nmcli -t line, honouring backslash escapes."""
    out, cur, esc = [], [], False
    for ch in line:
        if esc:
            cur.append(ch)
            esc = False
        elif ch == "\\":
            esc = True
        elif ch == ":":
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    return out


def nmcli_field(output: str, field: str):
    for line in output.splitlines():
        parts = split_terse(line)
        if parts and parts[0].startswith(field):
            return parts[1] if len(parts) > 1 else ""
    return ""


# ── bot config ─────────────────────────────────────────────────────────────

def load_bot_config() -> dict:
    try:
        data = json.loads(BOT_CONFIG.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def bot_token(config: dict | None = None) -> str:
    cfg = config if config is not None else load_bot_config()
    try:
        return str(cfg["telegram"]["api"]["token"] or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def save_bot_config(token: str | None, proxy: str | None, api_url: str | None):
    cfg = load_bot_config()
    tg = cfg.setdefault("telegram", {})
    api = tg.setdefault("api", {})
    if token is not None:
        api["token"] = token.strip()
    if proxy is not None:
        api["proxy"] = proxy.strip()
    if api_url is not None:
        api["custom_api_url"] = api_url.strip()
    BOT_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    tmp = BOT_CONFIG.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=4), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, BOT_CONFIG)
    if bot_token(cfg):
        (BOT_DIR / "bot_settings" / ".ready").write_text("1\n", encoding="utf-8")


def bot_state() -> dict:
    rc_active, active, _ = run(["systemctl", "is-active", BOT_SERVICE], timeout=10)
    rc_en, enabled, _ = run(["systemctl", "is-enabled", BOT_SERVICE], timeout=10)
    cfg = load_bot_config()
    token = bot_token(cfg)
    try:
        proxy = str(cfg["telegram"]["api"].get("proxy") or "")
        api_url = str(cfg["telegram"]["api"].get("custom_api_url") or "")
    except Exception:  # noqa: BLE001
        proxy = api_url = ""
    return {
        "active": active.strip() == "active",
        "state": active.strip() or "unknown",
        "enabled": enabled.strip() != "disabled",
        "enabled_state": enabled.strip(),
        "configured": bool(token),
        "token_tail": token[-4:] if token else "",
        "proxy": proxy,
        "custom_api_url": api_url,
    }


# ── network ────────────────────────────────────────────────────────────────

def default_route() -> bool:
    rc, out, _ = run(["ip", "-4", "route", "show", "default"], timeout=5)
    return rc == 0 and bool(out.strip())


def dns_ok(host="api.telegram.org") -> bool:
    try:
        socket.setdefaulttimeout(3)
        socket.getaddrinfo(host, 443)
        return True
    except Exception:  # noqa: BLE001
        return False


def wifi_state() -> dict:
    rc, out, _ = run(["nmcli", "-t", "-f", "NAME,DEVICE,TYPE", "con", "show", "--active"], timeout=10)
    ssid, iface = "", ""
    for line in out.splitlines():
        parts = split_terse(line)
        if len(parts) >= 3 and "wireless" in parts[2]:
            ssid, iface = parts[0], parts[1]
            break
    ip, gateway = "", ""
    if iface:
        rc2, out2, _ = run(["nmcli", "-t", "-f", "IP4.ADDRESS,IP4.GATEWAY", "device", "show", iface], timeout=10)
        ip = nmcli_field(out2, "IP4.ADDRESS")
        gateway = nmcli_field(out2, "IP4.GATEWAY")
    if not ip:
        rc3, out3, _ = run(["hostname", "-I"], timeout=5)
        ip = (out3.strip().split() or [""])[0]
    return {
        "connected": bool(ssid) and ssid != HOTSPOT_CON,
        "hotspot": ssid == HOTSPOT_CON,
        "ssid": ssid,
        "interface": iface,
        "ip": ip,
        "gateway": gateway,
        "online": default_route() and dns_ok(),
    }


def scan_networks():
    run(["nmcli", "--wait", "12", "device", "wifi", "rescan"], timeout=18)
    rc, out, err = run(["nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list"], timeout=20)
    if rc != 0:
        raise HTTPException(status_code=500, detail=err.strip() or "nmcli scan failed")
    found = {}
    for line in out.splitlines():
        parts = split_terse(line)
        if len(parts) < 3:
            continue
        ssid, signal_, security = parts[0].strip(), parts[1].strip(), parts[2].strip()
        if not ssid or ssid == "--":
            continue
        try:
            sig = int(signal_)
        except ValueError:
            sig = 0
        if ssid in found and found[ssid]["signal"] >= sig:
            continue
        found[ssid] = {"ssid": ssid, "signal": sig, "security": security}
    return sorted(found.values(), key=lambda x: -x["signal"])


def active_wifi_connection() -> str:
    rc, out, _ = run(["nmcli", "-t", "-f", "NAME,TYPE", "con", "show", "--active"], timeout=10)
    for line in out.splitlines():
        parts = split_terse(line)
        if len(parts) >= 2 and "wireless" in parts[1]:
            return parts[0]
    return ""


def start_hotspot():
    rc, out, err = run(["bash", HOTSPOT_SCRIPT], timeout=90)
    return rc, (out + err).strip()


def stop_hotspot():
    run(["nmcli", "con", "down", HOTSPOT_CON], timeout=20)


# ── system stats ───────────────────────────────────────────────────────────

def cpu_percent() -> float:
    def snap():
        with open("/proc/stat") as f:
            vals = [int(x) for x in f.readline().split()[1:8]]
        idle = vals[3] + vals[4]
        return idle, sum(vals)

    try:
        a = snap()
        time.sleep(0.25)
        b = snap()
        dt, di = b[1] - a[1], b[0] - a[0]
        return round(100.0 * (dt - di) / dt, 1) if dt else 0.0
    except Exception:  # noqa: BLE001
        return 0.0


def mem_info() -> dict:
    info = {}
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                key, _, rest = line.partition(":")
                val = int(rest.strip().split()[0])
                info[key] = val  # kB
        total = info.get("MemTotal", 0)
        avail = info.get("MemAvailable", 0)
        used = total - avail
        return {
            "total_mb": round(total / 1024),
            "used_mb": round(used / 1024),
            "percent": round(100.0 * used / total, 1) if total else 0.0,
        }
    except Exception:  # noqa: BLE001
        return {"total_mb": 0, "used_mb": 0, "percent": 0.0}


def temperature():
    for path in ("/sys/class/thermal/thermal_zone0/temp",):
        raw = read_file(path).strip()
        if raw:
            try:
                return round(int(raw) / 1000.0, 1)
            except ValueError:
                pass
    return None


def uptime_seconds() -> int:
    try:
        return int(float(read_file("/proc/uptime").split()[0]))
    except Exception:  # noqa: BLE001
        return 0


# ── app ────────────────────────────────────────────────────────────────────

def autostart_worker():
    """After boot, once internet appears, start the bot if it is configured."""
    for _ in range(120):  # up to 10 minutes
        if default_route() and dns_ok():
            break
        time.sleep(5)
    else:
        return
    time.sleep(15)
    state = bot_state()
    if not state["configured"] or state["active"]:
        return
    if state["enabled_state"] == "disabled":
        return
    run(["systemctl", "start", BOT_SERVICE], timeout=30)


@asynccontextmanager
async def lifespan(_app):
    threading.Thread(target=autostart_worker, daemon=True, name="bot-autostart").start()
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


# ── auth ───────────────────────────────────────────────────────────────────

@app.post("/api/login")
async def api_login(request: Request):
    try:
        data = await request.json()
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="bad request")
    password = str(data.get("password", ""))
    if not hmac.compare_digest(password, read_password()):
        await asyncio.sleep(0.6)
        raise HTTPException(status_code=401, detail="Неверный пароль")
    resp = JSONResponse({"ok": True})
    # Сессионная cookie без Expires: на Pi 3 нет RTC, и при неверных часах
    # браузер выбрасывал бы cookie с истёкшим сроком (вечный логин-цикл).
    resp.set_cookie("pl_session", session_token(), httponly=True, samesite="lax", path="/")
    return resp


@app.post("/api/logout")
async def api_logout(_=Depends(require_auth)):
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("pl_session", path="/")
    return resp


@app.post("/api/password")
async def api_change_password(request: Request, _=Depends(require_auth)):
    try:
        data = await request.json()
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="bad request")
    old = str(data.get("old", ""))
    new = str(data.get("new", ""))
    if not hmac.compare_digest(old, read_password()):
        raise HTTPException(status_code=401, detail="Неверный текущий пароль")
    if len(new) < 6:
        raise HTTPException(status_code=400, detail="Пароль должен быть не короче 6 символов")
    PASS_FILE.write_text(new + "\n", encoding="utf-8")
    os.chmod(PASS_FILE, 0o600)
    return {"ok": True}


# ── status ─────────────────────────────────────────────────────────────────

@app.get("/api/status")
async def api_status(_=Depends(require_auth)):
    stats = await asyncio.to_thread(lambda: {
        "cpu": cpu_percent(),
        "mem": mem_info(),
        "temp": temperature(),
        "disk": shutil.disk_usage("/"),
    })
    bot = await asyncio.to_thread(bot_state)
    wifi = await asyncio.to_thread(wifi_state)
    return {
        "version": VERSION,
        "hostname": socket.gethostname(),
        "uptime": uptime_seconds(),
        "bot": bot,
        "wifi": wifi,
        "system": {
            "cpu_percent": stats["cpu"],
            "mem": stats["mem"],
            "temp": stats["temp"],
            "disk": {
                "total_gb": round(stats["disk"].total / (1024 ** 3), 1),
                "used_gb": round(stats["disk"].used / (1024 ** 3), 1),
                "percent": round(100.0 * stats["disk"].used / stats["disk"].total, 1),
            },
        },
    }


@app.post("/api/system/{action}")
async def api_system(action: str, _=Depends(require_auth)):
    if action not in ("reboot", "shutdown"):
        raise HTTPException(status_code=400, detail="unknown action")
    cmd = ["systemctl", "reboot"] if action == "reboot" else ["systemctl", "poweroff"]
    await asyncio.to_thread(run, cmd, 10)
    return {"ok": True}


# ── bot ────────────────────────────────────────────────────────────────────

@app.get("/api/bot")
async def api_bot(_=Depends(require_auth)):
    return await asyncio.to_thread(bot_state)


@app.post("/api/bot/action")
async def api_bot_action(request: Request, _=Depends(require_auth)):
    data = await request.json()
    action = str(data.get("action", ""))
    if action not in ("start", "stop", "restart"):
        raise HTTPException(status_code=400, detail="unknown action")
    if action in ("start", "restart") and not bot_token():
        raise HTTPException(status_code=400, detail="Сначала укажите токен Telegram-бота")
    rc, out, err = await asyncio.to_thread(run, ["systemctl", action, BOT_SERVICE], 45)
    if rc != 0:
        raise HTTPException(status_code=500, detail=(err or out).strip() or "systemctl failed")
    return {"ok": True}


@app.post("/api/bot/enable")
async def api_bot_enable(request: Request, _=Depends(require_auth)):
    data = await request.json()
    enabled = bool(data.get("enabled", True))
    cmd = ["systemctl", "enable" if enabled else "disable", BOT_SERVICE]
    rc, out, err = await asyncio.to_thread(run, cmd, 30)
    if rc != 0:
        raise HTTPException(status_code=500, detail=(err or out).strip())
    return {"ok": True, "enabled": enabled}


@app.post("/api/bot/config")
async def api_bot_config(request: Request, _=Depends(require_auth)):
    data = await request.json()
    token = data.get("token")
    proxy = data.get("proxy")
    api_url = data.get("custom_api_url")
    token = None if token is None or not str(token).strip() else str(token)
    await asyncio.to_thread(save_bot_config, token, proxy, api_url)

    warning = None
    username = ""
    effective_token = bot_token()
    if effective_token:
        try:
            base = (str(api_url or "").strip() or "https://api.telegram.org").rstrip("/")
            kwargs = {"timeout": 10}
            if proxy and str(proxy).strip():
                p = str(proxy).strip()
                kwargs["proxy"] = p if "://" in p else f"http://{p}"
            async with httpx.AsyncClient(**kwargs) as client:
                resp = await client.get(f"{base}/bot{effective_token}/getMe")
                payload = resp.json()
                if not payload.get("ok"):
                    warning = "Telegram отклонил токен: " + str(payload.get("description", "ошибка"))
                else:
                    username = payload["result"].get("username", "")
        except Exception as exc:  # noqa: BLE001
            warning = f"Токен сохранён, но проверить его не удалось: {exc}"

    # Если бот уже работал — перезапустить с новыми настройками.
    if bot_token() and bot_state()["active"]:
        await asyncio.to_thread(run, ["systemctl", "restart", BOT_SERVICE], 45)

    return {"ok": True, "username": username, "warning": warning}


@app.get("/api/bot/logs")
async def api_bot_logs(n: int = 200, _=Depends(require_auth)):
    n = max(10, min(2000, int(n)))
    rc, out, err = await asyncio.to_thread(
        run, ["journalctl", "-u", BOT_SERVICE, "-n", str(n), "--no-pager", "-o", "cat"], 15)
    return {"logs": out if rc == 0 else (err or out)}


# ── wi-fi ──────────────────────────────────────────────────────────────────

@app.get("/api/wifi")
async def api_wifi(_=Depends(require_auth)):
    return await asyncio.to_thread(wifi_state)


@app.get("/api/wifi/scan")
async def api_wifi_scan(_=Depends(require_auth)):
    return {"networks": await asyncio.to_thread(scan_networks)}


def connect_wifi(ssid: str, password: str) -> None:
    if active_wifi_connection() == HOTSPOT_CON:
        stop_hotspot()
    cmd = ["nmcli", "--wait", "45", "device", "wifi", "connect", ssid]
    if password:
        cmd += ["password", password]
    rc, _out, _err = run(cmd, timeout=60)
    if rc != 0:
        # Не получилось — возвращаем точку доступа, чтобы не потерять доступ к панели.
        start_hotspot()


@app.post("/api/wifi/connect")
async def api_wifi_connect(request: Request, _=Depends(require_auth)):
    data = await request.json()
    ssid = str(data.get("ssid", "")).strip()
    password = str(data.get("password", ""))
    if not ssid:
        raise HTTPException(status_code=400, detail="Пустой SSID")
    if password and not 8 <= len(password) <= 63:
        raise HTTPException(status_code=400, detail="Пароль Wi-Fi должен быть 8–63 символа")

    # Подключение рвёт текущую сеть (если мы в точке доступа), поэтому
    # отвечаем сразу, а подключение выполняем в фоне.
    asyncio.create_task(asyncio.to_thread(connect_wifi, ssid, password))
    return {"ok": True, "pending": True}


@app.post("/api/wifi/hotspot")
async def api_wifi_hotspot(_=Depends(require_auth)):
    rc, text = await asyncio.to_thread(start_hotspot)
    if rc != 0:
        raise HTTPException(status_code=500, detail=text or "Не удалось включить точку доступа")
    return {"ok": True, "text": text}


# ── terminal ───────────────────────────────────────────────────────────────

@app.websocket("/ws/term")
async def ws_term(ws: WebSocket):
    if not cookie_ok(ws.cookies.get("pl_session")):
        await ws.close(code=4401)
        return
    await ws.accept()

    pid, fd = pty.fork()
    if pid == 0:  # child
        try:
            os.environ["TERM"] = "xterm-256color"
            os.environ["LANG"] = "C.UTF-8"
            os.chdir("/root")
            os.execv("/bin/bash", ["/bin/bash", "-l"])
        except Exception:  # noqa: BLE001
            os._exit(1)

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()

    def on_read():
        try:
            chunk = os.read(fd, 65536)
        except OSError:
            chunk = b""
        if chunk:
            queue.put_nowait(chunk)
        else:
            try:
                loop.remove_reader(fd)
            except Exception:  # noqa: BLE001
                pass
            queue.put_nowait(None)

    try:
        os.set_blocking(fd, False)
    except Exception:  # noqa: BLE001
        pass
    loop.add_reader(fd, on_read)

    async def writer():
        try:
            while True:
                raw = await ws.receive_text()
                try:
                    msg = json.loads(raw)
                except Exception:  # noqa: BLE001
                    continue
                kind = msg.get("t")
                if kind == "i":
                    data = str(msg.get("d", ""))
                    if data:
                        try:
                            os.write(fd, data.encode("utf-8", "replace"))
                        except OSError:
                            break
                elif kind == "r":
                    try:
                        cols = max(2, int(msg.get("c", 80)))
                        rows = max(2, int(msg.get("r", 24)))
                        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
                    except Exception:  # noqa: BLE001
                        pass
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            try:
                queue.put_nowait(None)
            except Exception:  # noqa: BLE001
                pass

    writer_task = asyncio.create_task(writer())
    try:
        while True:
            chunk = await queue.get()
            if chunk is None:
                break
            await ws.send_bytes(chunk)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        writer_task.cancel()
        try:
            await writer_task
        except BaseException:  # noqa: BLE001
            pass
        try:
            loop.remove_reader(fd)
        except Exception:  # noqa: BLE001
            pass
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass


# ── static ─────────────────────────────────────────────────────────────────

app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")


@app.get("/")
async def index():
    return FileResponse(BASE / "static" / "index.html")


@app.get("/favicon.ico")
async def favicon():
    return Response(status_code=204)
