"""Playerok OS — постоянный личный номер устройства.

Номер выводится из аппаратного идентификатора, поэтому:
  * у каждого физического устройства он свой;
  * после переустановки/перезаписи диска на той же машине он остаётся прежним;
  * при клонировании диска на другое устройство номер автоматически меняется.

Источники по приоритету:
  1. Raspberry Pi — серийный номер SoC (device-tree и /proc/cpuinfo);
  2. обычный ПК/сервер — DMI/SMBIOS: UUID продукта, затем серийный номер
     платы/изделия (эти строки прошивки не меняются при переустановке
     системы и не зависят от загрузочного диска);
  3. machine-id — если DMI недоступен;
  4. случайный ключ, который сохраняется рядом с номером.

Расхождение источников на Raspberry Pi (подмена device-tree/ядра) помечает
устройство как tampered. На ПК разные поля DMI законно различаются, поэтому
проверка tampered там не применяется.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import time
from pathlib import Path

# Корень ФС (для тестов): PLAYEROK_SYSROOT=/tmp/fakeroot.
SYSROOT = Path(os.environ.get("PLAYEROK_SYSROOT", "") or "/")


def _sysfile(path: str) -> Path:
    p = Path(path)
    if SYSROOT == Path("/"):
        return p
    try:
        p.relative_to(SYSROOT)
        return p
    except ValueError:
        pass
    parts = list(p.parts)
    if p.drive:
        parts = parts[1:]
    elif parts and parts[0] in ("/", "\\"):
        parts = parts[1:]
    return SYSROOT.joinpath(*parts) if parts else SYSROOT


IDENTITY_DIR = Path(os.environ.get("PLAYEROK_IDENTITY_DIR", "/etc/playerok-os"))
IDENTITY_FILE = IDENTITY_DIR / "device.json"
FALLBACK_SERIAL_FILE = IDENTITY_DIR / "serial"
SCHEMA = 2
NAMESPACE = b"playerok-os/device/v1:"
SERIAL_PATHS = (
    "/proc/device-tree/serial-number",
    "/sys/firmware/devicetree/base/serial-number",
)
PI_MODEL_PATHS = (
    "/proc/device-tree/model",
    "/sys/firmware/devicetree/base/model",
)
# Поля DMI/SMBIOS, которые есть только у «железных» ПК/серверов и ВМ.
DMI_ID_PATHS = (
    ("uuid", "/sys/class/dmi/id/product_uuid"),
    ("board_serial", "/sys/class/dmi/id/board_serial"),
    ("product_serial", "/sys/class/dmi/id/product_serial"),
)
DMI_GENERIC = {
    "", "0", "default string", "to be filled by o.e.m.", "not specified",
    "system serial number", "none", "n/a", "unknown", "chassis serial number",
    "00000000-0000-0000-0000-000000000000",
}


def _clean_serial(value: str) -> str:
    return value.replace("\x00", "").strip()


def _normalize_serial(value: str) -> str:
    value = _clean_serial(value).lower()
    if value.startswith("0x"):
        value = value[2:]
    value = value.lstrip("0")
    return value or "0"


def _cpuinfo_serial() -> str:
    try:
        for line in _sysfile("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.lower().startswith("serial"):
                return _clean_serial(line.split(":", 1)[1])
    except OSError:
        pass
    return ""


def _dmi_serial() -> tuple[str, str]:
    """(значение, имя поля) из DMI/SMBIOS или ("", "")."""
    for key, path in DMI_ID_PATHS:
        try:
            value = _clean_serial(_sysfile(path).read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            continue
        if value.lower() in DMI_GENERIC:
            continue
        return value, key
    return "", ""


def platform_family() -> str:
    """pi | pc | vm — без внешних зависимостей."""
    for path in PI_MODEL_PATHS:
        try:
            if _sysfile(path).read_text(encoding="utf-8", errors="ignore").strip("\x00\n "):
                return "pi"
        except OSError:
            continue
    try:
        name = _sysfile("/sys/class/dmi/id/product_name").read_text().strip().lower()
    except OSError:
        name = ""
    for marker in ("kvm", "qemu", "vmware", "virtualbox", "xen", "hyper-v",
                   "virtual machine", "proxmox", "bochs", "parallels"):
        if marker in name:
            return "vm"
    return "pc" if name else "unknown"


def serial_sources() -> dict[str, str]:
    """Все известные аппаратные идентификаторы. Расхождение = подмена."""
    sources: dict[str, str] = {}
    for path in SERIAL_PATHS:
        try:
            value = _normalize_serial(_sysfile(path).read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            value = ""
        if value:
            sources[path] = value
    cpu_raw = _cpuinfo_serial()
    if cpu_raw:
        sources["/proc/cpuinfo"] = _normalize_serial(cpu_raw)
    return sources


def is_tampered(sources: dict[str, str] | None = None) -> bool:
    """Разные источники выдают разные серийники — устройство/ядро подменены.

    Применяется только к Raspberry Pi: поля DMI у обычных ПК различаются
    штатно (UUID изделия ≠ серийный номер платы), и это не подмена.
    """
    if platform_family() != "pi":
        return False
    sources = sources if sources is not None else serial_sources()
    hardware = [v for k, v in sources.items() if k != "/etc/machine-id"]
    return len(set(hardware)) > 1


def hardware_serial() -> tuple[str, str]:
    """Вернуть (серийный номер, источник). Никогда не бросает исключение."""
    sources = serial_sources()
    # Приоритет — device-tree / cpuinfo, затем DMI, затем machine-id.
    for path in SERIAL_PATHS:
        if sources.get(path):
            return _normalize_serial(sources[path]), "hardware"
    if sources.get("/proc/cpuinfo"):
        return _normalize_serial(sources["/proc/cpuinfo"]), "hardware"
    dmi, field = _dmi_serial()
    if dmi:
        return f"dmi:{dmi.lower()}", f"dmi:{field}"
    try:
        raw_machine = _sysfile("/etc/machine-id").read_text(encoding="utf-8").strip()
    except OSError:
        raw_machine = ""
    if raw_machine:
        return _normalize_serial(raw_machine), "machine-id"

    # Последний вариант — случайный ключ, стабильный только для этой установки.
    try:
        value = _clean_serial(FALLBACK_SERIAL_FILE.read_text(encoding="utf-8"))
    except OSError:
        value = ""
    if not value:
        value = secrets.token_hex(16)
        try:
            FALLBACK_SERIAL_FILE.parent.mkdir(parents=True, exist_ok=True)
            FALLBACK_SERIAL_FILE.write_text(value + "\n", encoding="utf-8")
            os.chmod(FALLBACK_SERIAL_FILE, 0o600)
        except OSError:
            pass
    return value, "random"


def derive(serial: str) -> dict:
    digest = hashlib.sha256(NAMESPACE + serial.encode("utf-8")).hexdigest()
    code = digest[:8].upper()
    # 9-значный номер без ведущего нуля.
    number = str(100_000_000 + int(digest[8:16], 16) % 900_000_000)
    return {
        "schema": SCHEMA,
        "id": f"PLK-{code[:4]}-{code[4:]}",
        "number": number,
        "serial_sha256": hashlib.sha256(serial.encode("utf-8")).hexdigest(),
    }


def _load() -> dict:
    try:
        data = json.loads(IDENTITY_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: dict) -> dict:
    try:
        IDENTITY_DIR.mkdir(parents=True, exist_ok=True)
        tmp = IDENTITY_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(tmp, 0o644)
        os.replace(tmp, IDENTITY_FILE)
    except OSError:
        pass
    return data


def read_or_create(force: bool = False) -> dict:
    """Прочитать номер; при первом запуске или смене носителя — создать заново."""
    serial, source = hardware_serial()
    serial_hash = hashlib.sha256(serial.encode("utf-8")).hexdigest()

    data = {} if force else _load()
    valid = (
        data.get("schema") == SCHEMA
        and isinstance(data.get("id"), str)
        and isinstance(data.get("number"), str)
        and data.get("serial_sha256") == serial_hash
    )
    if not valid:
        data = derive(serial)
        data["created_at"] = int(time.time())
        data["source"] = source
        _save(data)
    elif not data.get("created_at"):
        data["created_at"] = int(time.time())
        data["source"] = source
        _save(data)

    data.setdefault("source", source)
    data["tampered"] = is_tampered()
    data["platform"] = platform_family()
    return data


def display(data: dict | None = None) -> str:
    data = data or read_or_create()
    return f"№ {data.get('number', '—')} · {data.get('id', '—')}"


if __name__ == "__main__":
    print(json.dumps(read_or_create(), ensure_ascii=False, indent=2))
