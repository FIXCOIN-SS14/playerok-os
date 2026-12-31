"""Playerok OS — ядро системы плагинов.

Плагин — папка в /opt/playerok-hub/plugins/<id>/ с манифестом plugin.json:

    {
      "id": "hello",
      "name": "Hello",
      "version": "1.0.0",
      "description": "…",
      "author": "…",
      "api": 1,
      "backend": "plugin.py",       // необязательно: FastAPI-модуль
      "service": ["playerok-hello.service"],  // необязательно
      "static": "static",           // необязательно: /plugin-static/<id>/
      "ui": "ui"                    // необязательно: /plugin/<id>/
    }

backend-модуль должен определить router (APIRouter) либо register(app, ctx).
Плагин получает API по префиксу /api/plugin/<id>.
Данные плагина — /etc/playerok-hub/plugin-data/<id>/ (не удаляются при обновлении).
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path

import license_core
import platform_info as plat

PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")

# Аппаратные требования из манифеста ("requires": ["wifi", "ethernet"]).
# Проверяются по реальному железу: на ПК без Wi-Fi плагин роутера не включится.
HARDWARE_REQUIREMENTS = {
    "wifi": ("Wi-Fi адаптер", lambda: plat.has_wifi()),
    "ethernet": ("проводной Ethernet", lambda: bool(plat.ethernet_iface())),
    "raspberry_pi": ("Raspberry Pi", lambda: plat.is_raspberry_pi()),
    "vcgencmd": ("vcgencmd (Raspberry Pi)", lambda: plat.has_vcgencmd()),
    "network_manager": ("NetworkManager", lambda: shutil.which("nmcli") is not None),
}


def missing_requirements(manifest: dict) -> list[str]:
    """Человекочитаемый список невыполненных аппаратных требований плагина."""
    missing = []
    for key in manifest.get("requires") or []:
        check = HARDWARE_REQUIREMENTS.get(str(key))
        if not check:
            continue
        label, probe = check
        try:
            ok = bool(probe())
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            missing.append(label)
    return missing


SERVICE_RE = re.compile(r"^[A-Za-z0-9_.@-]+\.(service|timer)$")
SCHEMA = 1
MAX_ZIP_BYTES = 32 * 1024 * 1024
MAX_UNPACKED_BYTES = 64 * 1024 * 1024
MAX_FILES = 2000

HUB_DIR = Path(os.environ.get("PLAYEROK_HUB_CFG", "/etc/playerok-hub"))
PLUGINS_DIR = Path(os.environ.get("PLAYEROK_PLUGINS_DIR", "/opt/playerok-hub/plugins"))
DATA_DIR = HUB_DIR / "plugin-data"
STATE_FILE = HUB_DIR / "plugins.json"
SYSTEMD_DIR = Path(os.environ.get("PLAYEROK_SYSTEMD_DIR", "/etc/systemd/system"))

LOAD_ERRORS: dict[str, str] = {}


class PluginError(RuntimeError):
    pass


@dataclass
class PluginContext:
    id: str
    directory: Path
    prefix: str
    data_dir: Path

    def config_path(self, name: str = "config.json") -> Path:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        return self.data_dir / name


# ── состояние ─────────────────────────────────────────────────────────────

def read_state() -> dict:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    enabled = data.get("enabled")
    installed = data.get("installed")
    return {
        "schema": SCHEMA,
        "enabled": [str(x) for x in enabled] if isinstance(enabled, list) else [],
        "installed": installed if isinstance(installed, dict) else {},
    }


def _write_state(data: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, STATE_FILE)


def enabled_ids() -> set[str]:
    return set(read_state()["enabled"])


def _set_enabled(pid: str, on: bool) -> None:
    data = read_state()
    ids = set(data["enabled"])
    if on:
        ids.add(pid)
    else:
        ids.discard(pid)
    data["enabled"] = sorted(ids)
    _write_state(data)


# ── манифесты ─────────────────────────────────────────────────────────────

def _norm_services(value) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    result = []
    for item in value:
        name = str(item).strip()
        if not name:
            continue
        if not SERVICE_RE.match(name):
            raise PluginError(f"недопустимое имя сервиса: {name}")
        result.append(name)
    return result


def plugin_manifest(pid: str) -> dict:
    if not PLUGIN_ID_RE.match(pid):
        raise PluginError("недопустимый id плагина")
    directory = PLUGINS_DIR / pid
    manifest_path = directory / "plugin.json"
    if not manifest_path.is_file():
        raise PluginError("плагин не найден")
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PluginError(f"plugin.json повреждён: {exc}") from exc
    if not isinstance(raw, dict):
        raise PluginError("plugin.json должен быть объектом")

    mid = str(raw.get("id") or "").strip()
    if mid and mid != pid:
        raise PluginError(f"id в манифесте ({mid}) не совпадает с папкой ({pid})")

    try:
        api_version = int(raw.get("api") or 1)
    except (TypeError, ValueError) as exc:
        raise PluginError("api в манифесте должен быть числом") from exc

    manifest = {
        "id": pid,
        "name": str(raw.get("name") or pid),
        "version": str(raw.get("version") or "0.0.0"),
        "description": str(raw.get("description") or ""),
        "author": str(raw.get("author") or ""),
        "api": api_version,
        "backend": str(raw.get("backend") or "").strip(),
        "service": _norm_services(raw.get("service")),
        "static": str(raw.get("static") or "").strip(),
        "ui": str(raw.get("ui") or "").strip(),
        "tab": raw.get("tab") if isinstance(raw.get("tab"), dict) else {},
        "license_required": bool(raw.get("license_required") or raw.get("license")),
        "requires": [str(x) for x in raw.get("requires", [])]
                    if isinstance(raw.get("requires"), list) else [],
    }
    if manifest["api"] != 1:
        raise PluginError(f"неподдерживаемая версия API плагина: {manifest['api']}")
    for key in ("backend", "static", "ui"):
        value = manifest[key]
        if value and not (directory / value).exists():
            raise PluginError(f"в манифесте указан отсутствующий путь: {key}={value}")
        if value and not (directory / value).resolve().is_relative_to(directory.resolve()):
            raise PluginError(f"путь {key} выходит за пределы плагина")
    return manifest


def _service_state(name: str) -> str:
    try:
        proc = subprocess.run(
            ["systemctl", "is-active", name],
            capture_output=True, text=True, timeout=8,
        )
        return (proc.stdout or proc.stderr).strip() or "unknown"
    except Exception as exc:  # noqa: BLE001
        return f"n/a: {exc}"


def list_plugins() -> list[dict]:
    enabled = enabled_ids()
    result: list[dict] = []
    if PLUGINS_DIR.is_dir():
        for directory in sorted(PLUGINS_DIR.iterdir(), key=lambda p: p.name.lower()):
            if not directory.is_dir() or directory.name.startswith("."):
                continue
            pid = directory.name
            try:
                manifest = plugin_manifest(pid)
            except Exception as exc:  # noqa: BLE001
                result.append({
                    "id": pid, "name": pid, "version": "—", "description": "",
                    "author": "", "enabled": pid in enabled, "error": str(exc),
                    "has_backend": False, "has_ui": False, "has_static": False,
                    "services": [], "service_state": {}, "load_error": "",
                    "tab": {},
                    "license_required": False,
                    "license": {"required": False, "valid": False,
                                "state": "none", "message": ""},
                })
                continue
            result.append({
                **{k: manifest[k] for k in
                   ("id", "name", "version", "description", "author",
                    "requires", "license_required")},
                "enabled": pid in enabled,
                "error": "",
                "has_backend": bool(manifest["backend"]),
                "has_ui": bool(manifest["ui"]),
                "has_static": bool(manifest["static"]),
                "tab": manifest.get("tab") if manifest.get("tab") else {},
                "services": manifest["service"],
                "service_state": {s: _service_state(s) for s in manifest["service"]},
                "load_error": LOAD_ERRORS.get(pid, ""),
                "requirements_missing": missing_requirements(manifest),
                "license": license_core.status(pid, manifest["license_required"]),
            })
    return result


# ── загрузка в панель ─────────────────────────────────────────────────────

def _import_module(pid: str, path: Path):
    module_name = f"playerok_plugin_{pid}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise PluginError(f"не удалось загрузить {path.name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(module_name, None)
        raise
    return module


def load_into_app(app) -> None:
    """Подключить включённые плагины. Вызывается один раз при старте панели."""
    from fastapi.staticfiles import StaticFiles

    LOAD_ERRORS.clear()
    for pid in sorted(enabled_ids()):
        directory = PLUGINS_DIR / pid
        try:
            manifest = plugin_manifest(pid)
            if manifest["license_required"]:
                lic = license_core.status(pid, True)
                if not lic.get("valid"):
                    raise PluginError("Нужна лицензия: " + str(lic.get("message") or "не установлена"))
            ctx = PluginContext(
                id=pid, directory=directory,
                prefix=f"/api/plugin/{pid}",
                data_dir=DATA_DIR / pid,
            )
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            ctx.data_dir.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(ctx.data_dir, 0o700)
            except OSError:
                pass

            backend = manifest["backend"]
            if backend:
                module = _import_module(pid, (directory / backend).resolve())
                if hasattr(module, "register"):
                    module.register(app, ctx)
                elif hasattr(module, "router"):
                    app.include_router(module.router, prefix=ctx.prefix, tags=[pid])
                else:
                    raise PluginError("backend не содержит router или register(app, ctx)")

            static = manifest["static"]
            if static:
                app.mount(
                    f"/plugin-static/{pid}",
                    StaticFiles(directory=(directory / static).resolve()),
                    name=f"plugin-static-{pid}",
                )
            ui = manifest["ui"]
            if ui:
                app.mount(
                    f"/plugin/{pid}",
                    StaticFiles(directory=(directory / ui).resolve(), html=True),
                    name=f"plugin-ui-{pid}",
                )
        except Exception as exc:  # noqa: BLE001
            LOAD_ERRORS[pid] = str(exc)
            print(f"[plugins] {pid}: {exc}", file=sys.stderr, flush=True)


# ── управление ────────────────────────────────────────────────────────────

def _run_systemctl(args: list[str], timeout: int = 30) -> tuple[int, str]:
    try:
        proc = subprocess.run(["systemctl", *args], capture_output=True,
                              text=True, timeout=timeout)
        return proc.returncode, ((proc.stderr or proc.stdout) or "").strip()
    except Exception as exc:  # noqa: BLE001
        return 1, str(exc)


def set_enabled(pid: str, on: bool) -> dict:
    manifest = plugin_manifest(pid)
    if on and manifest["license_required"]:
        lic = license_core.status(pid, True)
        if not lic.get("valid"):
            raise PluginError("Нужна лицензия: " + str(lic.get("message") or "не установлена"))
    if on:
        missing = missing_requirements(manifest)
        if missing:
            raise PluginError("Плагин недоступен на этом устройстве: нет "
                              + ", ".join(missing))
    data = read_state()
    installed = data.get("installed") if isinstance(data.get("installed"), dict) else {}
    installed[pid] = {
        **(installed.get(pid) if isinstance(installed.get(pid), dict) else {}),
        "version": manifest["version"],
        "changed_at": int(time.time()),
    }
    _write_state({**data, "installed": installed})

    warnings = []
    for service in manifest["service"]:
        rc, out = _run_systemctl(["enable" if on else "disable", "--now", service])
        if rc != 0:
            warnings.append(f"{service}: {out or 'systemctl failed'}")
    _set_enabled(pid, on)
    return {
        "ok": True,
        "id": pid,
        "enabled": on,
        "restart_required": bool(manifest["backend"]),
        "warnings": warnings,
    }


def set_all_disabled(pid: str) -> None:
    _set_enabled(pid, False)


def install_zip(data: bytes, update: bool = False) -> dict:
    if len(data) > MAX_ZIP_BYTES:
        raise PluginError("архив больше 32 МБ")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise PluginError("это не ZIP-архив") from exc

    with tempfile.TemporaryDirectory(prefix="playerok-plugin-") as tmp:
        root = Path(tmp) / "unpacked"
        root.mkdir()
        total = 0
        count = 0
        for info in zf.infolist():
            if info.is_dir():
                continue
            count += 1
            if count > MAX_FILES:
                raise PluginError("слишком много файлов в архиве")
            name = info.filename.replace("\\", "/")
            parts = Path(name).parts
            if not name or name.startswith("/") or ".." in parts or ":" in parts[0]:
                raise PluginError(f"недопустимый путь в архиве: {name}")
            total += info.file_size
            if total > MAX_UNPACKED_BYTES:
                raise PluginError("распакованный размер больше 64 МБ")
            target = root.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            with zf.open(info) as src, open(target, "wb") as dst:
                while True:
                    chunk = src.read(1024 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > MAX_UNPACKED_BYTES:
                        raise PluginError("файл в архиве больше 64 МБ")
                    dst.write(chunk)

        manifest_path = root / "plugin.json"
        base = root
        if not manifest_path.is_file():
            candidates = [p / "plugin.json" for p in root.iterdir()
                          if p.is_dir() and (p / "plugin.json").is_file()]
            if len(candidates) != 1:
                raise PluginError("в архиве нет plugin.json (или папок с ним несколько)")
            base = candidates[0].parent

        try:
            raw = json.loads((base / "plugin.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise PluginError(f"plugin.json повреждён: {exc}") from exc
        pid = str(raw.get("id") or base.name).strip()
        if not PLUGIN_ID_RE.match(pid):
            raise PluginError("недопустимый id плагина (a-z, 0-9, -, _, 2..32 символа)")

        # Проверяем манифест до копирования, во временной папке.
        if not isinstance(raw, dict):
            raise PluginError("plugin.json должен быть объектом")
        if str(raw.get("id") or pid) != pid:
            raise PluginError("id в манифесте не совпадает с папкой")

        target = PLUGINS_DIR / pid
        if target.exists() and not update:
            raise PluginError("плагин уже установлен — включите режим обновления")

        PLUGINS_DIR.mkdir(parents=True, exist_ok=True)
        staging = PLUGINS_DIR / f".{pid}.staging"
        backup = PLUGINS_DIR / f".{pid}.old"
        for leftover in (staging, backup):
            if leftover.exists():
                shutil.rmtree(leftover)
        shutil.copytree(base, staging)
        if target.exists():
            target.rename(backup)
        try:
            staging.rename(target)
        except OSError:
            if backup.exists() and not target.exists():
                backup.rename(target)
            raise
        if backup.exists():
            shutil.rmtree(backup)

        # systemd-юниты из systemd/ копируются в /etc/systemd/system.
        units_dir = target / "systemd"
        copied_units = []
        if units_dir.is_dir():
            for unit in sorted(units_dir.iterdir()):
                if unit.is_file() and SERVICE_RE.match(unit.name):
                    SYSTEMD_DIR.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(unit, SYSTEMD_DIR / unit.name)
                    try:
                        os.chmod(SYSTEMD_DIR / unit.name, 0o644)
                    except OSError:
                        pass
                    copied_units.append(unit.name)
            if copied_units:
                _run_systemctl(["daemon-reload"])

        data_state = read_state()
        installed = data_state.get("installed") if isinstance(data_state.get("installed"), dict) else {}
        installed[pid] = {
            "version": str(raw.get("version") or "0.0.0"),
            "installed_at": int(time.time()),
            "units": copied_units,
        }
        data_state["installed"] = installed
        _write_state(data_state)

        return {
            "ok": True,
            "id": pid,
            "version": installed[pid]["version"],
            "updated": update,
            "units": copied_units,
        }


def remove_plugin(pid: str) -> dict:
    if not PLUGIN_ID_RE.match(pid):
        raise PluginError("недопустимый id плагина")
    directory = PLUGINS_DIR / pid
    if not directory.is_dir():
        raise PluginError("плагин не найден")
    try:
        manifest = plugin_manifest(pid)
        services = manifest["service"]
        has_backend = bool(manifest["backend"])
    except PluginError:
        # Битый манифест не должен мешать удалить плагин.
        manifest = {"service": [], "backend": ""}
        services = []
        has_backend = False
    data = read_state()
    installed = data.get("installed") if isinstance(data.get("installed"), dict) else {}
    recorded_units = installed.get(pid, {}).get("units", []) \
        if isinstance(installed.get(pid), dict) else []
    package_units = []
    units_dir = directory / "systemd"
    if units_dir.is_dir():
        package_units = [unit.name for unit in units_dir.iterdir()
                         if unit.is_file() and SERVICE_RE.match(unit.name)]

    _set_enabled(pid, False)
    for service in services:
        _run_systemctl(["disable", "--now", service])
    if directory.exists():
        shutil.rmtree(directory)

    removed_units = []
    for name in sorted(set(recorded_units) | set(package_units)):
        unit = SYSTEMD_DIR / name
        if unit.exists():
            try:
                unit.unlink()
                removed_units.append(name)
            except OSError:
                pass
    if removed_units:
        _run_systemctl(["daemon-reload"])

    data = read_state()
    data["enabled"] = [x for x in data["enabled"] if x != pid]
    if isinstance(data.get("installed"), dict):
        data["installed"].pop(pid, None)
    _write_state(data)
    return {"ok": True, "id": pid, "removed_units": removed_units,
            "restart_required": has_backend}


def restart_hub(delay: int = 2) -> bool:
    try:
        proc = subprocess.run(
            ["systemd-run", "--unit=playerok-hub-restart", f"--on-active={delay}",
             "--collect", "systemctl", "restart", "playerok-hub"],
            capture_output=True, text=True, timeout=15,
        )
        return proc.returncode == 0
    except Exception:  # noqa: BLE001
        return False
