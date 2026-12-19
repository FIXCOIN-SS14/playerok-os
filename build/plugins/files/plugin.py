"""Playerok OS — плагин «Файлы».

Собственный API под /api/plugin/files/ и страница /plugin/files/.
"""
from __future__ import annotations

import asyncio
import errno
import os
import shutil

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

FS_MAX_ITEMS = 3000
router = APIRouter()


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
        raise HTTPException(status_code=400, detail="bad request") from None
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="bad request")
    return data


def _fs_list(path: str) -> list:
    items = []
    with os.scandir(path) as it:
        for i, entry in enumerate(it):
            if i >= FS_MAX_ITEMS:
                break
            try:
                try:
                    st = entry.stat()
                except OSError:
                    st = entry.stat(follow_symlinks=False)
                is_dir = entry.is_dir()
                items.append({
                    "name": entry.name, "dir": is_dir, "link": entry.is_symlink(),
                    "size": 0 if is_dir else st.st_size,
                    "mtime": int(st.st_mtime),
                })
            except OSError:
                items.append({"name": entry.name, "dir": False, "link": False,
                              "size": 0, "mtime": 0})
    items.sort(key=lambda x: (not x["dir"], x["name"].lower()))
    return items


@router.get("/list")
async def api_list(path: str = ""):
    p = fs_path(path)
    try:
        items = await asyncio.to_thread(_fs_list, p)
    except NotADirectoryError:
        raise HTTPException(status_code=400, detail="Это не папка") from None
    except OSError as e:
        raise fs_error(e) from None
    try:
        free = shutil.disk_usage(p).free
    except OSError:
        free = None
    return {"path": p, "parent": os.path.dirname(p) if p != "/" else None,
            "items": items, "free": free}


@router.get("/download")
async def api_download(path: str):
    p = fs_path(path)
    if not os.path.isfile(p):
        raise HTTPException(status_code=404, detail="Файл не найден")
    if not os.access(p, os.R_OK):
        raise HTTPException(status_code=403, detail="Нет доступа")
    return FileResponse(p, filename=os.path.basename(p))


@router.post("/mkdir")
async def api_mkdir(request: Request):
    data = await fs_json(request)
    target = os.path.join(fs_path(data.get("path")), fs_name(data.get("name")))
    try:
        await asyncio.to_thread(os.mkdir, target)
    except FileExistsError:
        raise HTTPException(status_code=409, detail="Такое имя уже есть") from None
    except OSError as e:
        raise fs_error(e) from None
    return {"ok": True}


@router.post("/rename")
async def api_rename(request: Request):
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
        raise fs_error(e) from None
    return {"ok": True}


def _remove(p: str) -> None:
    if os.path.islink(p) or not os.path.isdir(p):
        os.unlink(p)
    else:
        shutil.rmtree(p)


@router.post("/delete")
async def api_delete(request: Request):
    data = await fs_json(request)
    p = fs_path(data.get("path"))
    if p == "/":
        raise HTTPException(status_code=400, detail="Корень удалить нельзя")
    try:
        await asyncio.to_thread(_remove, p)
    except OSError as e:
        raise fs_error(e) from None
    return {"ok": True}


@router.put("/upload")
async def api_upload(request: Request, path: str, name: str, overwrite: int = 0):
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
        with open(tmp, "wb") as fh:
            async for chunk in request.stream():
                await asyncio.to_thread(fh.write, chunk)
                size += len(chunk)
        os.replace(tmp, dest)
    except OSError as e:
        raise fs_error(e) from None
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    return {"ok": True, "size": size}


def register(app, ctx):
    app.include_router(router, prefix=ctx.prefix, tags=["files"])
