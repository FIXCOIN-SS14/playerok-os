"""Playerok OS — плагин «Код».

Редактор файлов панели: app.py и static/*. Собственный API /api/plugin/code/.
"""
from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

CODE_ROOT = Path(os.environ.get("PLAYEROK_HUB_ROOT", "/opt/playerok-hub"))
CODE_FILES = [
    ("app.py", "Python — сервер и API панели"),
    ("plugin_system.py", "Python — система плагинов"),
    ("device_identity.py", "Python — личный номер устройства"),
    ("license_core.py", "Python — лицензии"),
    ("static/index.html", "HTML — разметка интерфейса"),
    ("static/app.js", "JS — логика интерфейса"),
    ("static/plugins.js", "JS — плагины"),
    ("static/style.css", "CSS — оформление"),
]
CODE_EXT = {".py", ".html", ".js", ".css", ".json", ".txt", ".md", ".sh", ".service", ".conf", ".env"}
CODE_MAX = 512 * 1024
router = APIRouter()


def run(cmd, timeout=20, cwd=None):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout: {' '.join(cmd)}"
    except FileNotFoundError:
        return 127, "", f"not found: {cmd[0]}"
    except Exception as exc:  # noqa: BLE001
        return 1, "", str(exc)


def read_file(path) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return ""


def fs_error(e: OSError) -> HTTPException:
    return HTTPException(status_code=400, detail=e.strerror or "Ошибка файловой системы")


async def fs_json(request: Request) -> dict:
    try:
        data = await request.json()
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="bad request") from None
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="bad request")
    return data


def code_path(raw) -> str:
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
    try:
        rel = os.path.relpath(p, str(CODE_ROOT))
        dst = CODE_ROOT / ".backups" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dst)
    except OSError:
        pass


def code_check_python(source: str, name: str = "app.py") -> None:
    name = os.path.basename(name or "app.py")
    tmpd = tempfile.mkdtemp(prefix="pl-code-check-")
    try:
        target = Path(tmpd) / name
        target.write_text(source, encoding="utf-8")
        rc, out, err = run([sys.executable, "-m", "py_compile", str(target)], timeout=20)
        if rc != 0:
            msg = (err or out).strip().splitlines()[-1:]
            raise HTTPException(status_code=400,
                                detail="Синтаксическая ошибка: " + (" ".join(msg) or "py_compile"))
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
            raise HTTPException(status_code=400,
                                detail="app.py не импортируется: " + (" | ".join(msg) or "ошибка"))
    finally:
        shutil.rmtree(tmpd, ignore_errors=True)


@router.get("/files")
async def api_files():
    return {"root": str(CODE_ROOT), "files": [
        {"rel": rel, "path": str(CODE_ROOT / rel), "label": label}
        for rel, label in CODE_FILES
    ]}


@router.get("/file")
async def api_file(path: str):
    p = code_path(path)
    return {"rel": os.path.relpath(p, str(CODE_ROOT)), "path": p,
            "content": read_file(p), "size": os.path.getsize(p),
            "mtime": int(os.path.getmtime(p))}


@router.post("/save")
async def api_save(request: Request):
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
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(content)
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
        raise fs_error(e) from None
    return {"ok": True, "needs_restart": p.endswith(".py"),
            "mtime": int(os.path.getmtime(p))}


@router.post("/restart")
async def api_restart():
    await asyncio.to_thread(code_check_python, read_file(str(CODE_ROOT / "app.py")))
    rc, out, err = await asyncio.to_thread(
        run, ["systemd-run", "--unit=playerok-hub-restart", "--on-active=2",
              "--collect", "systemctl", "restart", "playerok-hub"], 15)
    if rc != 0:
        raise HTTPException(status_code=500,
                            detail=(err or out).strip() or "systemd-run недоступен")
    return {"ok": True, "delayed": 2}


def register(app, ctx):
    app.include_router(router, prefix=ctx.prefix, tags=["code"])
