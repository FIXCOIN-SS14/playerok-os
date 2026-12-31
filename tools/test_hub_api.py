#!/usr/bin/env python3
"""Проверка веб-панели Playerok OS на «ПК» без Linux и Raspberry Pi.

Создаёт фальшивый корень ФС (Dell OptiPlex, один Ethernet, без Wi-Fi),
подменяет Unix-модули (fcntl/pty/termios) и поднимает FastAPI через
TestClient. Проверяет то, что легко сломать при переносе: платформенный
блок, определение Ethernet, отсутствие Wi-Fi, ID по DMI, требования плагинов.

Запуск (нужны fastapi и httpx):
    python3 tools/test_hub_api.py
Если зависимостей нет — тест аккуратно пропускается.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HUB = REPO / "build" / "hub"
TMP = Path(tempfile.mkdtemp(prefix="plk-hub-api-"))
ROOT = TMP / "root"
CFG = ROOT / "etc" / "playerok-hub"
PLUGINS = ROOT / "opt" / "playerok-hub" / "plugins"
STUBS = TMP / "stubs"
FAILED: list[str] = []


def write(path: Path, data: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data, encoding="utf-8")


def check(name: str, condition: bool, detail: object = "") -> None:
    print(f"  {'ok  ' if condition else 'FAIL'} {name}"
          + ("" if condition else f"  {detail}"))
    if not condition:
        FAILED.append(name)


def make_stubs() -> None:
    """Заглушки Unix-модулей, которые панель импортирует ради терминала."""
    write(STUBS / "fcntl.py",
          "def ioctl(*a, **k):\n    return 0\n\n"
          "def fcntl(*a, **k):\n    return 0\n\nLOCK_EX = 2\n")
    write(STUBS / "pty.py",
          "def fork():\n    raise OSError('not supported')\n\n"
          "def spawn(*a, **k):\n    raise OSError('not supported')\n\n"
          "def openpty(*a, **k):\n    raise OSError('not supported')\n")
    write(STUBS / "termios.py",
          "TIOCSWINSZ = 0\nECHO = 8\n\n"
          "def tcgetattr(*a, **k):\n    raise OSError\n\n"
          "def tcsetattr(*a, **k):\n    raise OSError\n")


def make_root() -> None:
    dmi = ROOT / "sys/class/dmi/id"
    write(dmi / "sys_vendor", "Dell Inc.\n")
    write(dmi / "product_name", "OptiPlex 7090\n")
    write(dmi / "board_name", "0K240Y\n")
    write(dmi / "product_uuid", "4f2d8b1c-1234-4abc-9def-001122334455\n")
    write(dmi / "board_serial", "CN1234567890\n")
    nic = ROOT / "sys/class/net/enp3s0"
    write(nic / "type", "1\n")
    write(nic / "address", "aa:bb:cc:dd:ee:01\n")
    write(nic / "carrier", "1\n")
    write(nic / "speed", "1000\n")
    write(nic / "device/uevent", "DRIVER=e1000e\n")
    write(ROOT / "sys/class/thermal/thermal_zone0/type", "x86_pkg_temp\n")
    write(ROOT / "sys/class/thermal/thermal_zone0/temp", "52125\n")
    write(ROOT / "etc/machine-id", "22222222222222222222222222222222\n")
    write(ROOT / "proc/meminfo",
          "MemTotal:       16000000 kB\nMemAvailable:   12000000 kB\n")
    write(ROOT / "proc/stat", "cpu  100 0 100 800 0 0 0 0 0 0\n")
    write(ROOT / "proc/uptime", "12345.67 1000.0\n")
    write(ROOT / "proc/loadavg", "0.11 0.22 0.33 1/100 1234\n")
    write(CFG / "pass", "testpass123\n")
    write(CFG / "secret", "s" * 64 + "\n")
    write(PLUGINS / "hwtest" / "plugin.json", json.dumps({
        "id": "hwtest", "name": "HW test", "version": "1.0.0",
        "requires": ["wifi", "ethernet"],
    }))


def main() -> int:
    try:
        import fastapi  # noqa: F401
        import httpx  # noqa: F401
    except ImportError as exc:
        print(f"Пропуск: нет fastapi/httpx ({exc}).")
        shutil.rmtree(TMP, ignore_errors=True)
        return 0

    make_stubs()
    make_root()
    os.environ.update({
        "PLAYEROK_SYSROOT": str(ROOT),
        "PLAYEROK_HUB_CFG": str(CFG),
        "PLAYEROK_IDENTITY_DIR": str(ROOT / "etc/playerok-os"),
        "PLAYEROK_PLUGINS_DIR": str(PLUGINS),
        "PLAYEROK_HUB_ROOT": str(ROOT / "opt/playerok-hub"),
        "PLAYEROK_TUNNEL_FILE": str(ROOT / "etc/playerok-tunnel.url"),
    })
    sys.path[:0] = [str(STUBS), str(HUB)]

    import app
    import device_identity
    import platform_info as plat
    import plugin_system
    from fastapi.testclient import TestClient

    client = TestClient(app.app)

    print("Платформа:")
    info = plat.describe()
    check("family=pc", info["family"] == "pc", info["family"])
    check("имя Dell", info["name"] == "Dell Inc. OptiPlex 7090", info["name"])
    check("ethernet=enp3s0", info["ethernet_iface"] == "enp3s0",
          info["ethernet_iface"])
    check("нет Wi-Fi", info["wifi"] is False)
    check("router_capable=False", info["router_capable"] is False)
    check("температура 52.1", plat.temperature() == 52.1, plat.temperature())

    print("ID устройства:")
    device = device_identity.read_or_create()
    check("ID по DMI", str(device["source"]).startswith("dmi:"), device["source"])
    check("platform=pc", device["platform"] == "pc", device["platform"])
    check("без tampered", device["tampered"] is False)

    print("Авторизация:")
    r = client.post("/api/login", json={"password": "wrong"})
    check("неверный пароль 401", r.status_code == 401, r.status_code)
    r = client.post("/api/login", json={"password": "testpass123"})
    check("верный пароль 200", r.status_code == 200, r.text)
    check("cookie выставлена", "pl_session" in r.cookies)

    print("API панели:")
    r = client.get("/api/status")
    data = r.json()
    check("status 200", r.status_code == 200, r.text)
    check("platform в статусе", data["platform"]["family"] == "pc",
          data["platform"])
    check("wifi.available=False", data["wifi"]["available"] is False, data["wifi"])
    check("temp в статусе", data["system"]["temp"] == 52.1,
          data["system"]["temp"])
    check("mem в ответе", "total_mb" in data["system"]["mem"],
          data["system"]["mem"])

    r = client.get("/api/device")
    device_api = r.json()
    check("device name", device_api["name"] == "Dell Inc. OptiPlex 7090",
          device_api.get("name"))
    check("device platform", device_api["platform"] == "pc",
          device_api.get("platform"))

    r = client.get("/api/wifi")
    check("/api/wifi не падает", r.status_code == 200, r.text)
    check("/api/wifi available", r.json().get("available") is False, r.json())
    r = client.get("/api/bot")
    check("/api/bot 200", r.status_code == 200, r.text)
    r = client.get("/")
    check("страница панели", r.status_code == 200 and "Playerok" in r.text,
          r.status_code)

    print("Требования плагинов:")
    missing = plugin_system.missing_requirements(
        plugin_system.plugin_manifest("hwtest"))
    check("нет Wi-Fi в требованиях", any("Wi-Fi" in item for item in missing), missing)
    check("ethernet есть", not any("Ethernet" in item for item in missing), missing)
    try:
        plugin_system.set_enabled("hwtest", True)
        check("включение без Wi-Fi блокируется", False, "исключения не было")
    except plugin_system.PluginError as exc:
        check("включение без Wi-Fi блокируется", "Wi-Fi" in str(exc), str(exc))

    shutil.rmtree(TMP, ignore_errors=True)
    print()
    if FAILED:
        print(f"Провалено: {len(FAILED)} — {', '.join(FAILED)}")
        return 1
    print("Все проверки пройдены.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
