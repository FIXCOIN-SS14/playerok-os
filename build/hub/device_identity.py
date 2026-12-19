"""Playerok OS — постоянный личный номер устройства.

Номер выводится из аппаратного серийного номера Raspberry Pi, поэтому:
  * у каждого физического устройства он свой;
  * после переустановки/перезаписи SD-карты на том же Pi он остаётся прежним;
  * при клонировании карты на другой Pi номер автоматически меняется.

Если аппаратный серийный номер недоступен (например, на ПК при разработке),
используется machine-id, а при его отсутствии — случайный ключ, который
сохраняется рядом с номером.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import time
from pathlib import Path

IDENTITY_DIR = Path(os.environ.get("PLAYEROK_IDENTITY_DIR", "/etc/playerok-os"))
IDENTITY_FILE = IDENTITY_DIR / "device.json"
FALLBACK_SERIAL_FILE = IDENTITY_DIR / "serial"
SCHEMA = 1
NAMESPACE = b"playerok-os/device/v1:"
SERIAL_PATHS = (
    "/proc/device-tree/serial-number",
    "/sys/firmware/devicetree/base/serial-number",
)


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
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.lower().startswith("serial"):
                return _clean_serial(line.split(":", 1)[1])
    except OSError:
        pass
    return ""


def serial_sources() -> dict[str, str]:
    """Все известные аппаратные идентификаторы. Расхождение = подмена."""
    sources: dict[str, str] = {}
    for path in SERIAL_PATHS:
        try:
            value = _normalize_serial(Path(path).read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            value = ""
        if value:
            sources[path] = value
    cpu = _normalize_serial(_cpuinfo_serial())
    if cpu:
        sources["/proc/cpuinfo"] = cpu
    return sources


def is_tampered(sources: dict[str, str] | None = None) -> bool:
    """Разные источники выдают разные серийники — устройство/ядро подменены."""
    sources = sources if sources is not None else serial_sources()
    hardware = [v for k, v in sources.items() if k != "/etc/machine-id"]
    return len(set(hardware)) > 1


def hardware_serial() -> tuple[str, str]:
    """Вернуть (серийный номер, источник). Никогда не бросает исключение."""
    sources = serial_sources()
    # Приоритет — device-tree / cpuinfo, затем machine-id.
    for path in SERIAL_PATHS:
        if sources.get(path):
            return _normalize_serial(sources[path]), "hardware"
    if sources.get("/proc/cpuinfo"):
        return _normalize_serial(sources["/proc/cpuinfo"]), "hardware"
    try:
        value = _normalize_serial(Path("/etc/machine-id").read_text(encoding="utf-8").strip())
    except OSError:
        value = ""
    if value:
        return value, "machine-id"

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
    return data


def display(data: dict | None = None) -> str:
    data = data or read_or_create()
    return f"№ {data.get('number', '—')} · {data.get('id', '—')}"


if __name__ == "__main__":
    print(json.dumps(read_or_create(), ensure_ascii=False, indent=2))
