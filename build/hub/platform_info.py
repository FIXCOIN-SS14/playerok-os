"""Playerok OS — сведения о платформе.

Единый источник правды о железе для панели, сторожа, скриптов overlay и
плагинов. Система рассчитана не только на Raspberry Pi 3, но и на
Raspberry Pi 4/5, Zero 2 W, Compute Module, мини-ПК и обычные x86_64/arm64
Linux-машины (в том числе виртуальные).

Всё, что зависит от железа, спрашивается здесь:
  * семейство (raspberry pi / пк / виртуальная машина) и человекочитаемое имя;
  * архитектура (arm64 / amd64 / armhf);
  * сетевые интерфейсы (имена eth0/wlan0 на Pi и enp3s0/wlp2s0 на ПК);
  * датчик температуры и флаги питания (vcgencmd есть только на Pi).

Модуль использует только стандартную библиотеку и никогда не бросает
исключений: на незнакомой системе он вернёт консервативные значения.
"""
from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import sys
from pathlib import Path

# Для тестов можно подменить корень файловой системы.
ROOT = Path(os.environ.get("PLAYEROK_SYSROOT", "") or "/")

# Виртуальные интерфейсы и интерфейсы контейнеров — не считаем «железом».
VIRTUAL_IFACE_PREFIXES = (
    "lo", "docker", "veth", "br-", "virbr", "vmnet", "tun", "tap", "wg",
    "tailscale", "zt", "cni", "flannel", "podman", "lxc", "lxd", "kube",
    "dummy", "bond", "team", "ifb", "sit", "gre", "ip6tnl",
)

# Известные строки DMI у виртуальных машин.
VIRTUAL_DMI_MARKERS = (
    "kvm", "qemu", "vmware", "virtualbox", "innotek", "xen", "bochs",
    "parallels", "bhyve", "hyper-v", "virtual machine", "proxmox",
    "openstack", "digitalocean", "google compute", "amazon ec2",
    "alibaba", "azure", "hetzner", "standard pc", "red hat",
    "utm", "apple virtualization",
)

# Датчики, которые действительно показывают температуру SoC/CPU.
THERMAL_HINTS = ("x86_pkg_temp", "cpu-thermal", "soc_thermal", "cpu_thermal",
                 "coretemp", "k10temp", "acpitz", "soc", "cpu")


def _path(path: str | Path) -> Path:
    """Путь внутри ROOT (для тестов можно подменить корень ФС)."""
    p = Path(path)
    if ROOT == Path("/"):
        return p
    try:
        p.relative_to(ROOT)          # уже внутри ROOT
        return p
    except ValueError:
        pass
    parts = list(p.parts)
    if p.drive:
        parts = parts[1:]
    elif parts and parts[0] in ("/", "\\"):
        parts = parts[1:]
    return ROOT.joinpath(*parts) if parts else ROOT


def _read(path: str | Path, default: str = "") -> str:
    try:
        return _path(path).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return default


def _read_clean(path: str | Path, default: str = "") -> str:
    return _read(path, default).replace("\x00", "").strip()


def _exists(path: str | Path) -> bool:
    try:
        return _path(path).exists()
    except OSError:
        return False


def _run(cmd: list[str], timeout: int = 4) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()
    except Exception:  # noqa: BLE001
        return 1, ""


# ── архитектура ────────────────────────────────────────────────────────────

def arch() -> str:
    """arm64 | amd64 | armhf | прочее. Совпадает с именами сборок."""
    machine = platform.machine().lower()
    if machine in ("aarch64", "arm64"):
        return "arm64"
    if machine in ("x86_64", "amd64", "x64"):
        return "amd64"
    if machine in ("armv7l", "armv6l", "armv8l"):
        return "armhf"
    if machine in ("i386", "i686", "x86"):
        return "i386"
    return machine or "unknown"


def bits() -> int:
    return 64 if sys.maxsize > 2 ** 32 else 32


# ── Raspberry Pi ───────────────────────────────────────────────────────────

PI_MODEL_PATHS = (
    "/proc/device-tree/model",
    "/sys/firmware/devicetree/base/model",
)


def _pi_model() -> str:
    for path in PI_MODEL_PATHS:
        value = _read_clean(path)
        if value:
            return value
    return ""


def is_raspberry_pi() -> bool:
    return bool(_pi_model())


def _pretty_pi(model: str) -> str:
    """«Raspberry Pi 4 Model B Rev 1.5» → «Raspberry Pi 4 Model B»."""
    model = re.sub(r"\s+Rev\s+[\d.]+.*$", "", model).strip()
    model = re.sub(r"\s+v\d+\.\d+$", "", model).strip()
    return model


def pi_generation(model: str) -> str:
    """«3», «4», «5», «zero2», «cm4», «400», «500», «unknown»."""
    low = (model or "").lower()
    if not low:
        return "unknown"
    if "zero 2" in low:
        return "zero2"
    if "compute module 5" in low or "cm5" in low:
        return "cm5"
    if "compute module 4" in low or "cm4" in low:
        return "cm4"
    if "compute module 3" in low:
        return "cm3"
    if "pi 500" in low:
        return "500"
    if "pi 400" in low:
        return "400"
    m = re.search(r"pi\s*(\d)", low)
    if m:
        return m.group(1)
    return "unknown"


# ── ПК / виртуальные машины ────────────────────────────────────────────────

def _dmi(field: str) -> str:
    return _read_clean(f"/sys/class/dmi/id/{field}")


def _is_generic(value: str) -> bool:
    low = value.strip().lower()
    return low in ("", "to be filled by o.e.m.", "system manufacturer",
                   "system product name", "default string", "unknown",
                   "not specified", "oem", "none", "n/a")


def dmi_info() -> dict:
    """Сведения DMI/SMBIOS. На Raspberry Pi их нет."""
    vendor = _dmi("sys_vendor") or _dmi("board_vendor")
    product = _dmi("product_name")
    board = _dmi("board_name")
    serial = _dmi("product_serial") or _dmi("board_serial")
    uuid = _dmi("product_uuid")
    return {
        "vendor": "" if _is_generic(vendor) else vendor,
        "product": "" if _is_generic(product) else product,
        "board": "" if _is_generic(board) else board,
        "serial": serial,
        "uuid": uuid,
    }


def is_virtual() -> bool:
    """Работаем в виртуальной машине/контейнере."""
    if _exists("/sys/hypervisor/type"):
        return True
    if _exists("/.dockerenv") or _exists("/run/.containerenv"):
        return True
    haystack = " ".join([
        _dmi("sys_vendor"), _dmi("product_name"), _dmi("board_vendor"),
        _read_clean("/sys/class/dmi/id/bios_vendor"),
    ]).lower()
    return any(marker in haystack for marker in VIRTUAL_DMI_MARKERS)


def family() -> str:
    """pi | pc | vm."""
    if is_raspberry_pi():
        return "pi"
    return "vm" if is_virtual() else "pc"


def model() -> str:
    if is_raspberry_pi():
        return _pi_model()
    info = dmi_info()
    return info["product"] or info["board"]


def name() -> str:
    """Человекочитаемое имя устройства для панели, сторожа и сообщений."""
    model_raw = _pi_model()
    if model_raw:
        return _pretty_pi(model_raw)
    info = dmi_info()
    product = info["product"]
    vendor = info["vendor"]
    if is_virtual():
        if product and not any(m in product.lower() for m in (
                "kvm", "qemu", "virtual machine", "virtualbox", "vmware")):
            return f"Виртуальная машина · {product}"
        return "Виртуальная машина"
    if product and vendor and vendor.lower() not in product.lower():
        return f"{vendor} {product}"
    if product:
        return product
    if vendor:
        return vendor
    return f"Компьютер ({arch()})"


# ── сетевые интерфейсы ─────────────────────────────────────────────────────

def _iface_kind(path: Path) -> str:
    try:
        if (path / "wireless").exists() or (path / "phy80211").exists():
            return "wifi"
    except OSError:
        pass
    try:
        if (path / "device" / "uevent").exists() or (path / "device").exists():
            return "ethernet"
    except OSError:
        pass
    # /sys/class/net/<if>/type: 1 = ethernet, 772 = loopback
    try:
        if (path / "type").read_text().strip() == "1":
            return "ethernet"
    except OSError:
        pass
    return "other"


def _is_virtual_iface(name: str) -> bool:
    low = name.lower()
    return any(low.startswith(prefix) for prefix in VIRTUAL_IFACE_PREFIXES)


def interfaces() -> list[dict]:
    """Физические сетевые интерфейсы (без lo/docker/veth/…)."""
    result: list[dict] = []
    base = ROOT / "sys/class/net"
    try:
        entries = sorted(base.iterdir())
    except OSError:
        return result
    for entry in entries:
        iface = entry.name
        if iface == "lo" or _is_virtual_iface(iface):
            continue
        kind = _iface_kind(entry)
        if kind == "other":
            continue
        item = {
            "name": iface,
            "kind": kind,
            "mac": _read_clean(entry / "address"),
            "carrier": _read_clean(entry / "carrier") == "1",
        }
        try:
            item["speed"] = int(_read_clean(entry / "speed") or 0)
        except ValueError:
            item["speed"] = 0
        result.append(item)
    return result


def wifi_iface() -> str:
    """Основной Wi-Fi интерфейс (wlan0 на Pi, wlp2s0 на ПК) или пусто."""
    for item in interfaces():
        if item["kind"] == "wifi":
            return item["name"]
    return ""


def ethernet_iface() -> str:
    """Основной проводной интерфейс (eth0 на Pi, enp3s0 на ПК) или пусто."""
    for item in interfaces():
        if item["kind"] == "ethernet":
            return item["name"]
    return ""


def has_wifi() -> bool:
    return bool(wifi_iface())


def router_capable() -> bool:
    """Режим роутера возможен только при Wi-Fi и отдельном Ethernet."""
    return bool(wifi_iface() and ethernet_iface())


def default_iface() -> str:
    rc, out = _run(["ip", "-4", "route", "show", "default"])
    if rc == 0:
        m = re.search(r"\bdev\s+(\S+)", out)
        if m:
            return m.group(1)
    return ""


# ── температура и питание ──────────────────────────────────────────────────

def thermal_source() -> str:
    """Путь к файлу с температурой в миллиградусах или пусто."""
    base = ROOT / "sys/class/thermal"
    try:
        zones = sorted(base.glob("thermal_zone*"))
    except OSError:
        zones = []
    best = ""
    for zone in zones:
        kind = _read_clean(zone / "type").lower()
        if any(hint in kind for hint in THERMAL_HINTS):
            best = str(zone / "temp")
            if kind in ("x86_pkg_temp", "cpu-thermal", "soc_thermal"):
                break
    if best:
        return best
    hwmon = ROOT / "sys/class/hwmon"
    try:
        for chip in sorted(hwmon.glob("hwmon*")):
            kind = _read_clean(chip / "name").lower()
            if any(hint in kind for hint in ("coretemp", "k10temp", "cpu")):
                for sensor in sorted(chip.glob("temp*_input")):
                    return str(sensor)
    except OSError:
        pass
    return ""


def temperature() -> float | None:
    """Температура в °C или None, если датчика нет."""
    path = thermal_source()
    if path:
        try:
            return round(int(_read_clean(path)) / 1000.0, 1)
        except (TypeError, ValueError):
            pass
    if _exists("/usr/bin/vcgencmd") or _exists("/usr/local/bin/vcgencmd"):
        rc, out = _run(["vcgencmd", "measure_temp"])
        if rc == 0:
            m = re.search(r"temp=([\d.]+)", out)
            if m:
                try:
                    return round(float(m.group(1)), 1)
                except ValueError:
                    pass
    return None


def has_vcgencmd() -> bool:
    for candidate in ("vcgencmd", "/usr/bin/vcgencmd", "/opt/vc/bin/vcgencmd"):
        if candidate.startswith("/"):
            if _exists(candidate):
                return True
        else:
            rc, _ = _run(["sh", "-c", f"command -v {candidate}"])
            if rc == 0:
                return True
    return False


def throttled() -> int | None:
    """Флаги питания/перегрева (vcgencmd get_throttled) или None.

    Есть только на Raspberry Pi; на ПК вернёт None, и сторож покажет
    температуру и память вместо них.
    """
    if not has_vcgencmd():
        return None
    rc, out = _run(["vcgencmd", "get_throttled"])
    if rc != 0:
        return None
    m = re.search(r"throttled=(0x[0-9a-fA-F]+)", out)
    if not m:
        return None
    try:
        return int(m.group(1), 16)
    except ValueError:
        return None


# ── память и ядра ──────────────────────────────────────────────────────────

def cores() -> int:
    try:
        return len(os.sched_getaffinity(0))  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return os.cpu_count() or 1


def mem_total_mb() -> int:
    try:
        for line in _read("/proc/meminfo").splitlines():
            if line.lower().startswith("memtotal"):
                return round(int(line.split()[1]) / 1024)
    except (IndexError, ValueError):
        pass
    return 0


# ── сводка ─────────────────────────────────────────────────────────────────

def describe() -> dict:
    """Полный снимок платформы (используется панелью и CLI)."""
    fam = family()
    info = dmi_info()
    model_raw = _pi_model()
    return {
        "family": fam,
        "is_pi": fam == "pi",
        "is_virtual": is_virtual(),
        "arch": arch(),
        "bits": bits(),
        "model": model_raw or info["product"] or info["board"],
        "model_short": _pretty_pi(model_raw) if model_raw else "",
        "pi_generation": pi_generation(model_raw) if model_raw else "",
        "name": name(),
        "vendor": info["vendor"],
        "board": info["board"],
        "cores": cores(),
        "mem_total_mb": mem_total_mb(),
        "wifi": has_wifi(),
        "wifi_iface": wifi_iface(),
        "ethernet_iface": ethernet_iface(),
        "router_capable": router_capable(),
        "interfaces": interfaces(),
        "thermal_source": thermal_source(),
        "vcgencmd": has_vcgencmd(),
    }


def main(argv: list[str]) -> int:
    data = describe()
    args = [a for a in argv[1:] if a]
    if not args or args[0] in ("-j", "--json", "json"):
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    commands = {
        "--name": lambda: data["name"],
        "--model": lambda: data["model"],
        "--family": lambda: data["family"],
        "--arch": lambda: data["arch"],
        "--wifi-iface": lambda: data["wifi_iface"],
        "--eth-iface": lambda: data["ethernet_iface"],
        "--temp": lambda: "" if temperature() is None else temperature(),
        "--is-pi": lambda: "1" if data["is_pi"] else "0",
        "--has-wifi": lambda: "1" if data["wifi"] else "0",
        "--has-eth": lambda: "1" if data["ethernet_iface"] else "0",
        "--router-capable": lambda: "1" if data["router_capable"] else "0",
        "--json": lambda: json.dumps(data, ensure_ascii=False),
    }
    for arg in args:
        if arg in commands:
            print(commands[arg]())
            return 0
        if arg.startswith("--field="):
            key = arg.split("=", 1)[1]
            value = data.get(key)
            print(json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else (value if value is not None else ""))
            return 0
        if arg in ("-h", "--help"):
            print("playerok-platform [--json | --field=KEY | --name | --model | --temp |\n"
                  "                  --wifi-iface | --eth-iface | --is-pi | --has-wifi |\n"
                  "                  --has-eth | --router-capable | --arch | --family]")
            return 0
    print(f"неизвестный аргумент: {args[0]}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
