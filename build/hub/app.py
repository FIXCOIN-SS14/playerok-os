#!/usr/bin/env python3
"""Playerok OS — minimal web control panel (FastAPI).

Serves the dashboard, bot control, Wi-Fi management and a root PTY terminal.
Runs on Raspberry Pi 3/4/5, mini-PCs and regular Linux machines as root on
port 80; hardware differences are handled by platform_info.
"""
import asyncio
import fcntl
import glob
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
import sys
import tempfile
import termios
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

import device_identity
import license_core
import platform_info as plat
import plugin_system

BASE = Path(__file__).resolve().parent
HUB_DIR = Path(os.environ.get("PLAYEROK_HUB_CFG", "/etc/playerok-hub"))
PASS_FILE = HUB_DIR / "pass"
SECRET_FILE = HUB_DIR / "secret"
BOT_DIR = Path("/root/playerokuniversal")
BOT_CONFIG = BOT_DIR / "bot_settings" / "config.json"
BOT_SERVICE = "playerokuniversal"
HOTSPOT_CON = "PlayerokOS"
HOTSPOT_SCRIPT = "/usr/local/bin/playerok-hotspot"
TUNNEL_FILE = Path(os.environ.get("PLAYEROK_TUNNEL_FILE", "/etc/playerok-tunnel.url"))
TUNNEL_SERVICE = "playerok-cloudflared"
ROUTER_MODE_FILE = Path("/run/playerok-router/mode")
ROUTER_CONF_DIR = Path("/etc/playerok-router")
AP_SSID_DEFAULT = "PlayerokOS"
AP_PASS_DEFAULT = "playerok1234"
CODE_ROOT = Path(os.environ.get("PLAYEROK_HUB_ROOT", "/opt/playerok-hub"))
CODE_FILES = [
    ("app.py", "Python — сервер и API панели"),
    ("plugin_system.py", "Python — система плагинов"),
    ("device_identity.py", "Python — личный номер устройства"),
    ("platform_info.py", "Python — определение платформы (Pi/ПК/ВМ)"),
    ("static/index.html", "HTML — разметка интерфейса"),
    ("static/router.html", "HTML — страница роутера"),
    ("static/app.js", "JS — логика интерфейса"),
    ("static/files.js", "JS — файловый менеджер"),
    ("static/code.js", "JS — редактор кода"),
    ("static/plugins.js", "JS — плагины"),
    ("static/style.css", "CSS — оформление"),
]
CODE_EXT = {".py", ".html", ".js", ".css", ".json", ".txt", ".md", ".sh", ".service", ".conf", ".env"}
CODE_MAX = 512 * 1024

VERSION = "1.1.0"


# ── helpers ────────────────────────────────────────────────────────────────

def run(cmd, timeout=20, input_text=None, cwd=None):
    """Run a command, never raise. Returns (rc, stdout, stderr)."""
    try:
        p = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout,
            input=input_text, cwd=cwd,
            env={**os.environ, "LANG": "C.UTF-8"},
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


def tunnel_url() -> str:
    """Внешний адрес панели (Cloudflare quick tunnel). Меняется при перезапуске."""
    url = read_file(TUNNEL_FILE).strip()
    if not url.startswith("https://"):
        rc, out, _ = run(
            ["journalctl", "-u", TUNNEL_SERVICE, "--no-pager", "-n", "300"], timeout=10)
        found = re.findall(r"https://[a-z0-9-]+\.trycloudflare\.com", out or "")
        url = found[-1] if found else ""
    return url if re.fullmatch(r"https://[A-Za-z0-9.\-]+", url) else ""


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
        "available": plat.has_wifi(),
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


def start_hotspot(restart=False):
    cmd = ["bash", HOTSPOT_SCRIPT]
    if restart:
        cmd.append("--restart")
    rc, out, err = run(cmd, timeout=90)
    return rc, (out + err).strip()


def stop_hotspot():
    run(["nmcli", "con", "down", HOTSPOT_CON], timeout=20)


# ── router mode ────────────────────────────────────────────────────────────

def router_mode_active() -> bool:
    return read_file(ROUTER_MODE_FILE).strip() == "router"


def hotspot_active() -> bool:
    rc, out, _ = run(["nmcli", "-t", "-f", "NAME,TYPE", "con", "show", "--active"], timeout=10)
    for line in out.splitlines():
        parts = split_terse(line)
        if len(parts) >= 2 and parts[0] == HOTSPOT_CON and "wireless" in parts[1]:
            return True
    return False


def sysfs(path: str, default: str = "") -> str:
    return read_file(path, default).strip()


def iface_dev_bytes(iface: str):
    """Принято/отдано байт счётчиками интерфейса (из /proc/net/dev)."""
    try:
        with open("/proc/net/dev", encoding="utf-8") as fh:
            for line in fh:
                if line.strip().startswith(iface + ":"):
                    fields = line.split(":", 1)[1].split()
                    return int(fields[0]), int(fields[8])
    except Exception:  # noqa: BLE001
        pass
    return 0, 0


def default_via(iface: str) -> bool:
    rc, out, _ = run(["ip", "-4", "route", "show", "default"], timeout=5)
    return rc == 0 and any(f"dev {iface}" in line for line in out.splitlines())


def nmcli_values(out: str, prefix: str) -> list:
    vals = []
    for line in (out or "").splitlines():
        parts = split_terse(line)
        if len(parts) >= 2 and parts[0].startswith(prefix):
            vals.append(parts[1])
    return vals


def wan_info() -> dict:
    # На Raspberry Pi это eth0, на ПК — enp3s0/enp1s0 и т. п.
    eth = plat.ethernet_iface()
    if not eth:
        return {
            "iface": "", "carrier": False, "connected": False, "ip": "",
            "prefix": "", "gateway": "", "dns": [], "mac": "", "speed": None,
            "online": False, "rx": 0, "tx": 0,
        }
    carrier = sysfs(f"/sys/class/net/{eth}/carrier") == "1"
    speed = None
    try:
        raw_speed = int(sysfs(f"/sys/class/net/{eth}/speed"))
        if raw_speed > 0:
            speed = raw_speed
    except ValueError:
        pass
    rc, out, _ = run(
        ["nmcli", "-t", "-f", "IP4.ADDRESS,IP4.GATEWAY,IP4.DNS", "device", "show", eth],
        timeout=10,
    )
    addr = (nmcli_values(out, "IP4.ADDRESS") or [""])[0]
    ip, _, prefix = addr.partition("/")
    gateway = (nmcli_values(out, "IP4.GATEWAY") or [""])[0]
    rx, tx = iface_dev_bytes(eth)
    return {
        "iface": eth,
        "carrier": carrier,
        "connected": carrier and bool(ip),
        "ip": ip,
        "prefix": prefix,
        "gateway": gateway,
        "dns": nmcli_values(out, "IP4.DNS"),
        "mac": sysfs(f"/sys/class/net/{eth}/address"),
        "speed": speed,
        "online": default_via(eth),
        "rx": rx,
        "tx": tx,
    }


def iw_info() -> dict:
    wifi = plat.wifi_iface()
    if not wifi:
        return {"channel": None, "freq": None}
    rc, out, _ = run(["iw", "dev", wifi, "info"], timeout=5)
    channel = freq = None
    m = re.search(r"channel\s+(\d+)\s+\((\d+)\s*MHz\)", out or "")
    if m:
        channel, freq = int(m.group(1)), int(m.group(2))
    return {"channel": channel, "freq": freq}


def iw_stations() -> list:
    """Клиенты, подключённые к точке доступа (iw station dump)."""
    wifi = plat.wifi_iface()
    if not wifi:
        return []
    rc, out, _ = run(["iw", "dev", wifi, "station", "dump"], timeout=5)
    if rc != 0:
        return []
    stations = []
    for block in re.split(r"\n(?=Station )", out or ""):
        m = re.search(r"Station\s+([0-9a-fA-F:]{17})", block)
        if not m:
            continue

        def number(pattern):
            mm = re.search(pattern, block)
            return int(mm.group(1)) if mm else None

        stations.append({
            "mac": m.group(1).lower(),
            "signal": number(r"signal:\s+(-?\d+)"),
            "rx": number(r"rx bytes:\s+(\d+)"),
            "tx": number(r"tx bytes:\s+(\d+)"),
            "connected": number(r"connected time:\s+(\d+)\s+seconds"),
        })
    return stations


def dhcp_leases() -> list:
    """Аренды DHCP от dnsmasq NetworkManager (MAC → IP, имя)."""
    paths = set(glob.glob("/var/lib/NetworkManager/dnsmasq-*.lease*"))
    paths.add("/var/lib/misc/dnsmasq.leases")
    rc, out, _ = run(["pgrep", "-af", "dnsmasq"], timeout=5)
    for m in re.finditer(r"--dhcp-leasefile=(\S+)", out or ""):
        paths.add(m.group(1))
    leases = []
    for path in paths:
        for line in read_file(path).splitlines():
            parts = line.split()
            if len(parts) >= 4:
                leases.append({
                    "mac": parts[1].lower(),
                    "ip": parts[2],
                    "hostname": "" if parts[3] == "*" else parts[3],
                })
    return leases


def arp_table() -> list:
    wifi = plat.wifi_iface()
    cmd = ["ip", "-4", "neigh", "show"]
    if wifi:
        cmd += ["dev", wifi]
    rc, out, _ = run(cmd, timeout=5)
    rows = []
    for line in (out or "").splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[3] == "lladdr" and parts[-1] not in ("FAILED", "INCOMPLETE"):
            rows.append({"ip": parts[0], "mac": parts[4].lower()})
    return rows


def ip_sort_key(ip: str):
    try:
        parts = tuple(int(x) for x in (ip or "").split("."))
        return parts if len(parts) == 4 else (999, 999, 999, 999)
    except ValueError:
        return (999, 999, 999, 999)


def router_clients() -> list:
    clients = {}
    for st in iw_stations():
        clients[st["mac"]] = {
            "mac": st["mac"], "ip": "", "hostname": "",
            "signal": st["signal"], "rx": st["rx"], "tx": st["tx"],
            "connected": st["connected"],
        }
    for row in arp_table():
        c = clients.setdefault(row["mac"], {
            "mac": row["mac"], "ip": "", "hostname": "",
            "signal": None, "rx": None, "tx": None, "connected": None,
        })
        c["ip"] = row["ip"]
    for lease in dhcp_leases():
        c = clients.get(lease["mac"])
        if c:
            if not c["ip"]:
                c["ip"] = lease["ip"]
            if lease["hostname"]:
                c["hostname"] = lease["hostname"]
    return sorted(clients.values(), key=lambda c: ip_sort_key(c.get("ip", "")))


def load_ap_config() -> dict:
    ssid = read_file(ROUTER_CONF_DIR / "ssid").rstrip("\r\n") or AP_SSID_DEFAULT
    password = read_file(ROUTER_CONF_DIR / "pass").rstrip("\r\n") or AP_PASS_DEFAULT
    return {"ssid": ssid, "password": password}


def wifi_client_info() -> dict:
    rc, out, _ = run(["nmcli", "-t", "-f", "NAME,DEVICE,TYPE", "con", "show", "--active"], timeout=10)
    ssid, dev = "", ""
    for line in out.splitlines():
        parts = split_terse(line)
        if len(parts) >= 3 and "wireless" in parts[2] and parts[0] != HOTSPOT_CON:
            ssid, dev = parts[0], parts[1]
            break
    ip = ""
    if dev:
        rc2, out2, _ = run(["nmcli", "-t", "-f", "IP4.ADDRESS", "device", "show", dev], timeout=10)
        ip = (nmcli_values(out2, "IP4.ADDRESS") or [""])[0].partition("/")[0]
    return {"ssid": ssid, "ip": ip}


def ap_info() -> dict:
    active = hotspot_active()
    info = iw_info()
    ip = ""
    wifi = plat.wifi_iface()
    if active and wifi:
        rc, out, _ = run(["nmcli", "-t", "-f", "IP4.ADDRESS", "device", "show", wifi], timeout=10)
        ip = (nmcli_values(out, "IP4.ADDRESS") or [""])[0].partition("/")[0]
    cfg = load_ap_config()
    return {
        "active": active,
        "ssid": cfg["ssid"] if active else "",
        "ip": ip or ("10.42.0.1" if active else ""),
        "channel": info["channel"] if active else None,
        "freq": info["freq"] if active else None,
        "band": "2.4 ГГц" if active and info["freq"] else "",
        "security": "WPA2" if active else "",
        "clients": len(iw_stations()) if active else 0,
    }


def router_snapshot() -> dict:
    mode = router_mode_active()
    hotspot = hotspot_active()
    wifi = plat.wifi_iface()
    eth = plat.ethernet_iface()
    lan_rx, lan_tx = iface_dev_bytes(wifi) if wifi else (0, 0)
    return {
        "mode": mode,
        "capable": plat.router_capable(),
        "cable": bool(eth) and sysfs(f"/sys/class/net/{eth}/carrier") == "1",
        "hotspot": hotspot,
        "wan": wan_info(),
        "ap": ap_info(),
        "lan": {"rx": lan_rx, "tx": lan_tx},
        "clients": router_clients() if hotspot else [],
        "wifi": wifi_client_info(),
        "system": {
            "hostname": socket.gethostname(),
            "uptime": uptime_seconds(),
            "temp": temperature(),
            "load": read_file("/proc/loadavg").split()[:3],
            "version": VERSION,
        },
    }


def apply_ap_config():
    """Дать браузеру получить ответ и пересоздать точку доступа с новыми SSID/паролем."""
    marker = ROUTER_MODE_FILE.parent / "updating"
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(str(int(time.time())), encoding="utf-8")
        time.sleep(1)
        start_hotspot(True)
    finally:
        try:
            marker.unlink()
        except OSError:
            pass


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
    """Температура SoC/CPU: thermal_zone, hwmon или vcgencmd (только Pi)."""
    return plat.temperature()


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
    if router_mode_active():
        return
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
    stored = read_password()
    if not stored:
        raise HTTPException(status_code=503, detail="Пароль ещё не задан — дождитесь первичной настройки")
    if not hmac.compare_digest(password, stored):
        await asyncio.sleep(0.6)
        raise HTTPException(status_code=401, detail="Неверный пароль")
    resp = JSONResponse({"ok": True})
    # Сессионная cookie без Expires: у Raspberry Pi нет RTC, и при неверных
    # часах браузер выбрасывал бы cookie с истёкшим сроком (вечный логин-цикл).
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
    device = await asyncio.to_thread(device_identity.read_or_create)
    info = await asyncio.to_thread(plat.describe)
    return {
        "version": VERSION,
        "hostname": socket.gethostname(),
        "device": {
            "id": device.get("id", ""),
            "number": device.get("number", ""),
        },
        "platform": {
            "family": info["family"],
            "name": info["name"],
            "model": info["model"],
            "arch": info["arch"],
            "wifi": info["wifi"],
            "wifi_iface": info["wifi_iface"],
            "ethernet_iface": info["ethernet_iface"],
            "router_capable": info["router_capable"],
            "vcgencmd": info["vcgencmd"],
        },
        "uptime": uptime_seconds(),
        "bot": bot,
        "wifi": wifi,
        "tunnel": await asyncio.to_thread(tunnel_url),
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
    if action in ("start", "restart") and router_mode_active():
        raise HTTPException(status_code=409, detail="Режим роутера: бот временно отключён")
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


# ── router page API ────────────────────────────────────────────────────────

@app.get("/api/router")
async def api_router(_=Depends(require_auth)):
    return await asyncio.to_thread(router_snapshot)


@app.get("/api/router/wifi")
async def api_router_wifi_get(_=Depends(require_auth)):
    return await asyncio.to_thread(load_ap_config)


@app.post("/api/router/wifi")
async def api_router_wifi_set(request: Request, _=Depends(require_auth)):
    try:
        data = await request.json()
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="bad request")
    ssid = str(data.get("ssid", "")).strip()
    password = str(data.get("password", ""))
    if not ssid or len(ssid.encode("utf-8")) > 32 or any(ord(ch) < 32 for ch in ssid):
        raise HTTPException(status_code=400, detail="Имя Wi-Fi: 1–32 символа без управляющих символов")
    if not (8 <= len(password) <= 63) or not password.isascii() or any(ord(ch) < 32 for ch in password):
        raise HTTPException(status_code=400, detail="Пароль Wi-Fi: 8–63 ASCII-символа")

    ROUTER_CONF_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(ROUTER_CONF_DIR, 0o700)
    for name, value in (("ssid", ssid), ("pass", password)):
        path = ROUTER_CONF_DIR / name
        tmp = path.with_suffix(".tmp")
        tmp.write_text(value + "\n", encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(path)

    restart = router_mode_active() or hotspot_active()
    if restart:
        asyncio.create_task(asyncio.to_thread(apply_ap_config))
    return {"ok": True, "pending": restart}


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


# ── файловый менеджер ──────────────────────────────────────────────────────

import errno  # noqa: E402

FS_MAX_ITEMS = 3000


def fs_path(raw) -> str:
    raw = str(raw or "").strip()
    if not raw:
        raw = "/root" if os.path.isdir("/root") else "/"
    if not raw.startswith("/") or "\x00" in raw:
        raise HTTPException(status_code=400, detail="Нужен абсолютный путь")
    return os.path.normpath(raw)


def fs_name(raw) -> str:
    name = str(raw or "").strip()
    if not name or "/" in name or "\\" in name or "\x00" in name or name in (".", ".."):
        raise HTTPException(status_code=400, detail="Некорректное имя")
    return name


def fs_error(e: OSError) -> HTTPException:
    if e.errno == errno.ENOSPC:
        return HTTPException(status_code=507, detail="Недостаточно места на диске")
    if e.errno in (errno.EACCES, errno.EPERM):
        return HTTPException(status_code=403, detail="Нет доступа")
    if e.errno == errno.ENOENT:
        return HTTPException(status_code=404, detail="Не найдено")
    return HTTPException(status_code=400, detail=e.strerror or "Ошибка файловой системы")


async def fs_json(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="bad request")
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="bad request")
    return data


def _fs_list(p: str) -> list:
    items = []
    with os.scandir(p) as it:
        for i, e in enumerate(it):
            if i >= FS_MAX_ITEMS:
                break
            try:
                try:
                    st = e.stat()
                except OSError:
                    st = e.stat(follow_symlinks=False)
                is_dir = e.is_dir()
                items.append({"name": e.name, "dir": is_dir, "link": e.is_symlink(),
                              "size": 0 if is_dir else st.st_size, "mtime": int(st.st_mtime)})
            except OSError:
                items.append({"name": e.name, "dir": False, "link": False, "size": 0, "mtime": 0})
    items.sort(key=lambda x: (not x["dir"], x["name"].lower()))
    return items


@app.get("/api/fs/list")
async def api_fs_list(path: str = "", _=Depends(require_auth)):
    p = fs_path(path)
    try:
        items = await asyncio.to_thread(_fs_list, p)
    except NotADirectoryError:
        raise HTTPException(status_code=400, detail="Это не папка")
    except OSError as e:
        raise fs_error(e)
    try:
        free = shutil.disk_usage(p).free
    except OSError:
        free = None
    return {"path": p, "parent": os.path.dirname(p) if p != "/" else None, "items": items, "free": free}


@app.get("/api/fs/download")
async def api_fs_download(path: str, _=Depends(require_auth)):
    p = fs_path(path)
    if not os.path.isfile(p):
        raise HTTPException(status_code=404, detail="Файл не найден")
    if not os.access(p, os.R_OK):
        raise HTTPException(status_code=403, detail="Нет доступа")
    return FileResponse(p, filename=os.path.basename(p))


@app.post("/api/fs/mkdir")
async def api_fs_mkdir(request: Request, _=Depends(require_auth)):
    data = await fs_json(request)
    target = os.path.join(fs_path(data.get("path")), fs_name(data.get("name")))
    try:
        await asyncio.to_thread(os.mkdir, target)
    except FileExistsError:
        raise HTTPException(status_code=409, detail="Такое имя уже есть")
    except OSError as e:
        raise fs_error(e)
    return {"ok": True}


@app.post("/api/fs/rename")
async def api_fs_rename(request: Request, _=Depends(require_auth)):
    data = await fs_json(request)
    src = fs_path(data.get("path"))
    if src == "/":
        raise HTTPException(status_code=400, detail="Корень переименовать нельзя")
    dst = os.path.join(os.path.dirname(src), fs_name(data.get("name")))
    if os.path.lexists(dst):
        raise HTTPException(status_code=409, detail="Такое имя уже есть")
    try:
        await asyncio.to_thread(os.rename, src, dst)
    except OSError as e:
        raise fs_error(e)
    return {"ok": True}


def _fs_remove(p: str) -> None:
    if os.path.islink(p) or not os.path.isdir(p):
        os.unlink(p)
    else:
        shutil.rmtree(p)


@app.post("/api/fs/delete")
async def api_fs_delete(request: Request, _=Depends(require_auth)):
    data = await fs_json(request)
    p = fs_path(data.get("path"))
    if p == "/":
        raise HTTPException(status_code=400, detail="Корень удалить нельзя")
    try:
        await asyncio.to_thread(_fs_remove, p)
    except OSError as e:
        raise fs_error(e)
    return {"ok": True}


# Загрузка: «сырое» тело запроса (PUT), без multipart — не нужны доп. пакеты.
@app.put("/api/fs/upload")
async def api_fs_upload(request: Request, path: str, name: str, overwrite: int = 0, _=Depends(require_auth)):
    d = fs_path(path)
    dest = os.path.join(d, fs_name(name))
    if not os.path.isdir(d):
        raise HTTPException(status_code=404, detail="Папка не найдена")
    if os.path.isdir(dest):
        raise HTTPException(status_code=400, detail="Это имя занято папкой")
    if os.path.lexists(dest) and not overwrite:
        raise HTTPException(status_code=409, detail="Файл уже существует")
    tmp = dest + ".part"
    size = 0
    try:
        with open(tmp, "wb") as f:
            async for chunk in request.stream():
                await asyncio.to_thread(f.write, chunk)
                size += len(chunk)
        os.replace(tmp, dest)
    except OSError as e:
        raise fs_error(e)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    return {"ok": True, "size": size}


# ── редактор кода панели ───────────────────────────────────────────────────

def code_path(raw) -> str:
    """Разрешить только файлы панели (app.py и static/) и только текстовые."""
    raw = str(raw or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="Не указан файл")
    p = raw if raw.startswith("/") else str(CODE_ROOT / raw)
    p = os.path.realpath(p)
    root = os.path.realpath(str(CODE_ROOT))
    if not (p == root or p.startswith(root + os.sep)):
        raise HTTPException(status_code=403, detail="Можно редактировать только файлы панели")
    rel = os.path.relpath(p, root)
    if rel.split(os.sep)[0] in ("venv", "__pycache__"):
        raise HTTPException(status_code=403, detail="Эта папка не редактируется")
    if os.path.splitext(p)[1].lower() not in CODE_EXT:
        raise HTTPException(status_code=400, detail="Этот тип файла не поддерживается")
    if not os.path.isfile(p):
        raise HTTPException(status_code=404, detail="Файл не найден")
    if os.path.getsize(p) > CODE_MAX:
        raise HTTPException(status_code=413, detail="Файл слишком большой (макс. 512 КБ)")
    return p


def code_backup(p: str) -> None:
    """Копия предыдущей версии в /opt/playerok-hub/.backups (не отдаётся наружу)."""
    try:
        rel = os.path.relpath(p, str(CODE_ROOT))
        dst = CODE_ROOT / ".backups" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dst)
    except OSError:
        pass


def code_check_python(source: str, name: str = "app.py") -> None:
    """Проверить, что Python-файл панели компилируется (app.py — ещё и импортируется)."""
    name = os.path.basename(name or "app.py")
    tmpd = tempfile.mkdtemp(prefix="pl-hub-check-")
    try:
        app_file = Path(tmpd) / name
        app_file.write_text(source, encoding="utf-8")
        rc, out, err = run([sys.executable, "-m", "py_compile", str(app_file)], timeout=20)
        if rc != 0:
            msg = (err or out).strip().splitlines()[-1:]
            raise HTTPException(status_code=400, detail="Синтаксическая ошибка: " + (" ".join(msg) or "py_compile"))
        if name != "app.py":
            return
        os.symlink(str(CODE_ROOT / "static"), str(Path(tmpd) / "static"))
        rc, out, err = run(
            [sys.executable, "-c",
             "import sys; sys.path.insert(0, '.'); sys.path.insert(0, "
             + repr(str(CODE_ROOT)) + "); import app; print('IMPORT_OK')"],
            timeout=40, cwd=tmpd)
        if rc != 0 or "IMPORT_OK" not in out:
            msg = (err or out).strip().splitlines()[-3:]
            raise HTTPException(status_code=400, detail="app.py не импортируется: " + (" | ".join(msg) or "ошибка"))
    finally:
        shutil.rmtree(tmpd, ignore_errors=True)


@app.get("/api/code/files")
async def api_code_files(_=Depends(require_auth)):
    return {"root": str(CODE_ROOT), "files": [
        {"rel": rel, "path": str(CODE_ROOT / rel), "label": label}
        for rel, label in CODE_FILES
    ]}


@app.get("/api/code/file")
async def api_code_file(path: str, _=Depends(require_auth)):
    p = code_path(path)
    return {
        "rel": os.path.relpath(p, str(CODE_ROOT)),
        "path": p,
        "content": read_file(p),
        "size": os.path.getsize(p),
        "mtime": int(os.path.getmtime(p)),
    }


@app.post("/api/code/save")
async def api_code_save(request: Request, _=Depends(require_auth)):
    data = await fs_json(request)
    p = code_path(data.get("path"))
    content = data.get("content")
    if not isinstance(content, str):
        raise HTTPException(status_code=400, detail="Нет содержимого файла")
    if len(content.encode("utf-8")) > CODE_MAX:
        raise HTTPException(status_code=413, detail="Файл слишком большой (макс. 512 КБ)")
    if p.endswith(".py"):
        await asyncio.to_thread(code_check_python, content, os.path.basename(p))

    st = os.stat(p)
    code_backup(p)
    tmp = p + ".edit-tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(content)
        os.chmod(tmp, st.st_mode & 0o777)
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except OSError:
            pass
        os.replace(tmp, p)
    except OSError as e:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise fs_error(e)
    return {"ok": True, "needs_restart": p.endswith(".py"), "mtime": int(os.path.getmtime(p))}


@app.post("/api/code/restart")
async def api_code_restart(_=Depends(require_auth)):
    # Ещё раз проверяем app.py перед перезапуском.
    await asyncio.to_thread(code_check_python, read_file(str(CODE_ROOT / "app.py")))
    rc, out, err = await asyncio.to_thread(
        run, ["systemd-run", "--unit=playerok-hub-restart", "--on-active=2", "--collect",
              "systemctl", "restart", "playerok-hub"], 15)
    if rc != 0:
        raise HTTPException(status_code=500, detail=(err or out).strip() or "systemd-run недоступен")
    return {"ok": True, "delayed": 2}


# ── устройство и плагины ──────────────────────────────────────────────────

@app.get("/api/device")
async def api_device(_=Depends(require_auth)):
    data = await asyncio.to_thread(device_identity.read_or_create)
    return {
        "id": data.get("id", ""),
        "number": data.get("number", ""),
        "created_at": data.get("created_at"),
        "source": data.get("source", ""),
        "platform": data.get("platform", ""),
        "name": plat.name(),
        "tampered": bool(data.get("tampered")),
    }


@app.get("/api/plugins")
async def api_plugins(_=Depends(require_auth)):
    plugins = await asyncio.to_thread(plugin_system.list_plugins)
    return {
        "plugins": plugins,
        "directory": str(plugin_system.PLUGINS_DIR),
        "device": await asyncio.to_thread(license_core.device_block),
    }


@app.post("/api/plugins/install")
async def api_plugin_install(request: Request, update: bool = False,
                             _=Depends(require_auth)):
    body = await request.body()
    if not body:
        raise HTTPException(status_code=400, detail="Пустой архив")
    try:
        result = await asyncio.to_thread(plugin_system.install_zip, body, update)
    except plugin_system.PluginError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {**result, "enabled": False}


@app.post("/api/plugins/{pid}/license")
async def api_plugin_license(pid: str, request: Request, _=Depends(require_auth)):
    try:
        await asyncio.to_thread(plugin_system.plugin_manifest, pid)
    except plugin_system.PluginError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    raw = await request.body()
    if not raw:
        raise HTTPException(status_code=400, detail="Пустой файл лицензии")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=400, detail="Лицензия должна быть текстовым файлом") from exc
    try:
        result = await asyncio.to_thread(license_core.store, pid, text)
    except license_core.LicenseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {**result, "license": await asyncio.to_thread(
        license_core.status, pid, True)}


@app.delete("/api/plugins/{pid}/license")
async def api_plugin_license_remove(pid: str, _=Depends(require_auth)):
    await asyncio.to_thread(license_core.remove, pid)
    return {"ok": True, "license": await asyncio.to_thread(
        license_core.status, pid, True)}


@app.post("/api/plugins/{pid}/enable")
async def api_plugin_enable(pid: str, _=Depends(require_auth)):
    try:
        result = await asyncio.to_thread(plugin_system.set_enabled, pid, True)
    except plugin_system.PluginError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if result.get("restart_required"):
        result["restart_scheduled"] = await asyncio.to_thread(
            plugin_system.restart_hub, 2)
    return result


@app.post("/api/plugins/{pid}/disable")
async def api_plugin_disable(pid: str, _=Depends(require_auth)):
    try:
        result = await asyncio.to_thread(plugin_system.set_enabled, pid, False)
    except plugin_system.PluginError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if result.get("restart_required"):
        result["restart_scheduled"] = await asyncio.to_thread(
            plugin_system.restart_hub, 2)
    return result


@app.delete("/api/plugins/{pid}")
async def api_plugin_remove(pid: str, _=Depends(require_auth)):
    try:
        result = await asyncio.to_thread(plugin_system.remove_plugin, pid)
    except plugin_system.PluginError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if result.get("restart_required"):
        result["restart_scheduled"] = await asyncio.to_thread(
            plugin_system.restart_hub, 2)
    return result


@app.middleware("http")
async def plugin_guard(request: Request, call_next):
    """Плагины не должны обходить авторизацию панели и работать выключенными."""
    path = request.url.path
    enabled = plugin_system.enabled_ids()
    for prefix, pid in (("/api/fs/", "files"),
                        ("/api/code/", "code"),
                        ("/api/router/", "router")):
        if path.startswith(prefix) and pid not in enabled:
            return JSONResponse({"detail": "Плагин выключен"}, status_code=404)
    if path.startswith("/api/plugin/") and not cookie_ok(request.cookies.get("pl_session")):
        return JSONResponse({"detail": "unauthorized"}, status_code=401)
    if (path.startswith("/plugin/") or path.startswith("/plugin-static/")) \
            and not cookie_ok(request.cookies.get("pl_session")):
        return RedirectResponse("/", status_code=303)
    return await call_next(request)


# ── static ─────────────────────────────────────────────────────────────────

app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")


@app.get("/")
async def index():
    if router_mode_active() and "router" in plugin_system.enabled_ids():
        return FileResponse(BASE / "static" / "router.html")
    return FileResponse(BASE / "static" / "index.html")


@app.get("/go")
async def go_page(request: Request):
    """Локальная страница: показывает актуальный внешний адрес панели."""
    if not cookie_ok(request.cookies.get("pl_session")):
        return RedirectResponse("/", status_code=303)
    if "tunnel" not in plugin_system.enabled_ids():
        return RedirectResponse("/", status_code=303)
    url = await asyncio.to_thread(tunnel_url)
    local = str(request.base_url).rstrip("/")
    if url:
        main = (f'<a class="addr" href="{url}" target="_blank" rel="noopener">{url}</a>'
                '<div class="hint">Нажмите на адрес, чтобы открыть панель снаружи</div>')
        copy_btn = '<button id="copy">Скопировать адрес</button>'
    else:
        main = '<div class="addr off">Туннель не запущен</div>'
        copy_btn = ""
    page = f"""<!doctype html>
<html lang="ru"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#070b10">
<meta http-equiv="refresh" content="15">
<title>Адрес Playerok OS</title>
<style>
:root{{--bg:#070b10;--card:#0e151d;--line:#1e2a37;--text:#dbe6ef;--muted:#8296a8;--accent:#35d6a4}}
*{{box-sizing:border-box}}
body{{margin:0;min-height:100vh;display:grid;place-items:center;padding:20px;
 background:radial-gradient(900px 500px at 20% -10%,rgba(53,214,164,.10),transparent 60%),
            radial-gradient(700px 500px at 100% 10%,rgba(74,168,255,.10),transparent 55%),var(--bg);
 color:var(--text);font:15px/1.5 system-ui,"Segoe UI",Roboto,Arial,sans-serif}}
.card{{width:min(660px,100%);background:var(--card);border:1px solid var(--line);border-radius:18px;
 padding:26px;box-shadow:0 24px 70px rgba(0,0,0,.45)}}
.brand{{display:flex;align-items:center;gap:9px;font-size:15px;color:var(--muted);letter-spacing:.2px}}
.brand i{{width:10px;height:10px;border-radius:50%;background:var(--accent);box-shadow:0 0 14px var(--accent)}}
.brand b{{color:var(--text)}}
h1{{font-size:20px;margin:16px 0 4px;font-weight:650}}
p.sub{{margin:0 0 18px;color:var(--muted);font-size:13.5px}}
.addr{{display:block;font:600 clamp(15px,3.6vw,20px)/1.35 ui-monospace,"Cascadia Mono",Consolas,monospace;
 color:var(--accent);text-decoration:none;word-break:break-all;padding:16px;border:1px solid var(--line);
 border-radius:12px;background:#0a1118}}
.addr:hover{{border-color:var(--accent)}}
.addr.off{{color:var(--muted);font-weight:500;text-align:center}}
.hint{{margin:10px 0 0;color:var(--muted);font-size:13px}}
.row{{display:flex;flex-wrap:wrap;gap:10px;margin-top:18px;align-items:center}}
button{{appearance:none;border:1px solid var(--line);background:#111b25;color:var(--text);
 padding:10px 16px;border-radius:10px;font:inherit;cursor:pointer}}
button:hover{{border-color:var(--accent);color:var(--accent)}}
.meta{{margin-top:20px;padding-top:16px;border-top:1px dashed var(--line);color:var(--muted);font-size:13px}}
.meta b{{color:var(--text);font-weight:500;word-break:break-all}}
.note{{margin-top:12px;color:var(--muted);font-size:12.5px;line-height:1.55}}
</style></head><body>
<div class="card">
  <div class="brand"><i></i>Playerok <b>OS</b></div>
  <h1>Внешний адрес панели</h1>
  <p class="sub">Обновляется каждые 15 секунд. Адрес меняется после перезагрузки устройства.</p>
  {main}
  <div class="row">{copy_btn}<button onclick="location.reload()">Обновить</button></div>
  <div class="meta">Локально панель: <b>{local}</b></div>
  <div class="note">Страница обновляется автоматически. Если адрес сменился, откройте эту страницу заново.</div>
</div>
<script>
const a = document.querySelector(".addr[href]");
const b = document.getElementById("copy");
if (a && b) b.addEventListener("click", async () => {{
  const t = a.textContent;
  try {{ await navigator.clipboard.writeText(t); b.textContent = "Скопировано"; }}
  catch (e) {{
    const s = document.createElement("textarea"); s.value = t; document.body.appendChild(s);
    s.select(); try {{ document.execCommand("copy"); b.textContent = "Скопировано"; }} catch (_) {{}}
    s.remove();
  }}
}});
</script>
</body></html>"""
    return HTMLResponse(page)


@app.get("/favicon.ico")
async def favicon():
    return Response(status_code=204)


# Включённые плагины подключаются к панели при старте. Чтобы изменения
# вступили в силу, панель перезапускается (это делает API включения/выключения).
plugin_system.load_into_app(app)
