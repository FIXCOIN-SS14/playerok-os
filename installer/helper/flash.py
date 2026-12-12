#!/usr/bin/env python3
"""Playerok OS — помощник записи образа на диск Windows.

Запускается с правами администратора из установщика. Пишет .img/.img.xz на
физический диск, предварительно проверяя, что это НЕ системный диск Windows.
После записи пытается сохранить профиль первичной настройки на FAT32-раздел
загрузки.

Вывод — JSON-строки:
  {"type":"log","message":"..."}
  {"type":"progress","stage":"write","bytes":...,"total":...,"percent":...}
  {"type":"error","message":"..."}
  {"type":"done"}
"""
import argparse
import ctypes
import hashlib
import json
import lzma
import os
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
LOG_PATH = None

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
CreateFileW = kernel32.CreateFileW
CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                        wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
CreateFileW.restype = wintypes.HANDLE
WriteFile = kernel32.WriteFile
WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_char_p, wintypes.DWORD,
                      ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
WriteFile.restype = wintypes.BOOL
FlushFileBuffers = kernel32.FlushFileBuffers
FlushFileBuffers.argtypes = [wintypes.HANDLE]
FlushFileBuffers.restype = wintypes.BOOL
CloseHandle = kernel32.CloseHandle
CloseHandle.argtypes = [wintypes.HANDLE]
CloseHandle.restype = wintypes.BOOL
DeviceIoControl = kernel32.DeviceIoControl
DeviceIoControl.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
    wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
]
DeviceIoControl.restype = wintypes.BOOL

FSCTL_LOCK_VOLUME = 0x00090018
FSCTL_DISMOUNT_VOLUME = 0x00090020
FSCTL_UNLOCK_VOLUME = 0x0009001C


def emit(**kw):
    # ASCII-safe JSON: не зависит от кодовой страницы консоли Windows.
    line = json.dumps(kw, ensure_ascii=True)
    print(line, flush=True)
    if LOG_PATH:
        try:
            with open(LOG_PATH, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass


def log(message):
    emit(type="log", message=str(message))


def fail(message):
    emit(type="error", message=str(message))
    sys.exit(1)


def ps(script, timeout=90):
    cmd = [
        "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
        "-Command",
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
        "$OutputEncoding=[Console]::OutputEncoding; " + script,
    ]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                       encoding="utf-8", errors="replace")
    if p.returncode != 0:
        detail = (p.stderr or p.stdout or "").strip()
        raise RuntimeError((detail + "\nCMD: " + script).strip())
    return (p.stdout or "").strip().lstrip("﻿")


def system_disk_number():
    drive = os.environ.get("SystemDrive", "C:").rstrip(":")
    out = ps(f"(Get-Partition -DriveLetter {drive}).DiskNumber")
    return int(out.splitlines()[-1].strip())


def disk_meta(number):
    raw = ps(
        f"Get-Disk -Number {int(number)} | "
        "Select-Object Number,FriendlyName,Size,BusType,MediaType,IsSystem,IsBoot,"
        "IsReadOnly,IsOffline,PartitionStyle | ConvertTo-Json -Compress"
    )
    return json.loads(raw)


def verify_target(number, expected_system):
    meta = disk_meta(number)
    sys_number = system_disk_number()
    if int(meta.get("Number", -1)) != int(number):
        raise RuntimeError("Диск не найден")
    if meta.get("IsSystem") or meta.get("IsBoot"):
        raise RuntimeError("Это системный диск Windows — запись запрещена")
    if int(number) == sys_number:
        raise RuntimeError("Это системный диск Windows — запись запрещена")
    if expected_system is not None and int(number) == int(expected_system):
        raise RuntimeError("Это системный диск Windows — запись запрещена")
    if meta.get("IsReadOnly"):
        raise RuntimeError("Диск защищён от записи")
    if meta.get("IsOffline"):
        raise RuntimeError("Диск отключён (offline) — включите его в управлении дисками")
    return meta, sys_number


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def diskpart_clean(number):
    script = f"select disk {int(number)}\nclean\nrescan\n"
    fd, path = tempfile.mkstemp(suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(script)
        p = subprocess.run(["diskpart", "/s", path], capture_output=True,
                           text=True, timeout=180, encoding="utf-8", errors="replace")
        output = ((p.stdout or "") + (p.stderr or "")).strip()
        if p.returncode != 0:
            raise RuntimeError(output or "diskpart завершился с ошибкой")
        if "error" in output.lower() or "ошиб" in output.lower():
            raise RuntimeError(output)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def clear_disk(number):
    """Очистка через PowerShell: надёжнее diskpart при смонтированных томах."""
    ps(
        f"Clear-Disk -Number {int(number)} -RemoveData -RemoveOEM -Confirm:$false "
        "-ErrorAction Stop; Update-HostStorageCache"
    )


def make_temp_volume(number):
    """Создаёт временный FAT32-том (отдельный .ps1 — так надёжнее с -File)."""
    script = f"""$ErrorActionPreference = 'Stop'
try {{
  Initialize-Disk -Number {int(number)} -PartitionStyle MBR -Confirm:$false -ErrorAction Stop
}} catch {{
  if ($_.Exception.Message -notmatch 'already') {{ throw }}
}}
Update-HostStorageCache
Get-Disk | Update-Disk | Out-Null
$p = New-Partition -DiskNumber {int(number)} -UseMaximumSize -AssignDriveLetter -ErrorAction Stop
Format-Volume -DriveLetter $p.DriveLetter -FileSystem FAT32 -NewFileSystemLabel PLAYEROK -Confirm:$false -ErrorAction Stop | Out-Null
[string]$p.DriveLetter
"""
    fd, path = tempfile.mkstemp(suffix=".ps1")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(script)
        p = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive",
             "-ExecutionPolicy", "Bypass", "-File", path],
            capture_output=True, text=True, timeout=180,
            encoding="utf-8", errors="replace",
        )
        out = ((p.stdout or "") + (p.stderr or "")).strip()
        if p.returncode != 0:
            raise RuntimeError(out or "не удалось создать временный том")
        letter = (p.stdout or "").strip().lstrip("﻿")[:1]
        if not letter:
            raise RuntimeError(out or "не удалось определить букву тома")
        return letter
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def lock_volume(letter):
    """Блокирует и размонтирует том, чтобы Windows не перехватил диск при записи."""
    path = f"\\\\.\\{letter}:"
    handle = CreateFileW(path, GENERIC_READ | GENERIC_WRITE,
                         FILE_SHARE_READ | FILE_SHARE_WRITE, None,
                         OPEN_EXISTING, 0, None)
    if not handle or handle == INVALID_HANDLE_VALUE:
        raise RuntimeError(f"не удалось открыть том {letter}:")
    done = wintypes.DWORD()
    if not DeviceIoControl(handle, FSCTL_LOCK_VOLUME, None, 0, None, 0,
                           ctypes.byref(done), None):
        if not DeviceIoControl(handle, FSCTL_DISMOUNT_VOLUME, None, 0, None, 0,
                               ctypes.byref(done), None):
            CloseHandle(handle)
            raise RuntimeError(f"не удалось заблокировать том {letter}:")
    return handle


def set_disk_offline(number, offline):
    """Не даём Windows монтировать разделы, пока идёт запись образа."""
    value = "$true" if offline else "$false"
    out = ps(
        f"Set-Disk -Number {int(number)} -IsOffline {value} -ErrorAction Stop; "
        f"(Get-Disk -Number {int(number)}).IsOffline"
    )
    return out.strip().lower() == "true"


def open_physical(number):
    device = f"\\\\.\\PhysicalDrive{int(number)}"
    handle = CreateFileW(device, GENERIC_READ | GENERIC_WRITE,
                         FILE_SHARE_READ | FILE_SHARE_WRITE, None,
                         OPEN_EXISTING, 0, None)
    if not handle or handle == INVALID_HANDLE_VALUE:
        err = ctypes.get_last_error()
        raise RuntimeError(f"Не удалось открыть {device} (код {err})")
    return handle


def write_image(handle, image, total):
    opener = lzma.open if image.lower().endswith(".xz") else open
    written = 0
    last_emit = 0.0
    with opener(image, "rb") as src:
        while True:
            chunk = src.read(8 * 1024 * 1024)
            if not chunk:
                break
            done = wintypes.DWORD()
            ok = WriteFile(handle, chunk, len(chunk), ctypes.byref(done), None)
            if not ok or done.value != len(chunk):
                err = ctypes.get_last_error()
                raise RuntimeError(f"Ошибка записи на диск (код {err})")
            written += done.value
            now = time.time()
            if now - last_emit > 0.4:
                last_emit = now
                percent = round(100.0 * written / total, 1) if total else None
                emit(type="progress", stage="write", bytes=written, total=total,
                     percent=percent)
    FlushFileBuffers(handle)
    return written


def wait_for_boot_volume(disk, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            out = ps(
                f"$p = Get-Partition -DiskNumber {int(disk)} | "
                "Where-Object { $_.Type -like '*FAT32*' -or $_.Type -eq 'IFS' } | "
                "Select-Object -First 1; "
                "$letter = $null; "
                "if ($p) { "
                "  if (-not $p.DriveLetter) { "
                "    try { Add-PartitionAccessPath -DiskNumber $p.DiskNumber -PartitionNumber $p.PartitionNumber -AssignDriveLetter -ErrorAction Stop } catch {}; "
                "    Start-Sleep -Milliseconds 500; $p = Get-Partition -DiskNumber $p.DiskNumber -PartitionNumber $p.PartitionNumber; "
                "  }; "
                "  $letter = $p.DriveLetter; "
                "}; "
                "$letter"
            )
            letter = (out or "").strip()
            if letter:
                return letter[0]
        except Exception:  # noqa: BLE001
            pass
        time.sleep(2)
    return ""


def write_profile(disk, profile_path):
    if not profile_path:
        return ""
    try:
        data = json.load(open(profile_path, "r", encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        log(f"профиль не прочитан: {exc}")
        return ""
    emit(type="progress", stage="finalize", percent=None)
    letter = wait_for_boot_volume(disk)
    if not letter:
        log("FAT32-раздел загрузки не найден — настройки можно ввести при первом запуске")
        return ""
    target = f"{letter}:\\playerok-profile.json"
    try:
        with open(target, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        log(f"профиль первичной настройки записан на {letter}:")
        return target
    except OSError as exc:
        log(f"не удалось записать профиль на {letter}: {exc}")
        return ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--disk", type=int, required=True)
    ap.add_argument("--system-disk", type=int, default=None)
    ap.add_argument("--image", default="")
    ap.add_argument("--sha256", default="")
    ap.add_argument("--total", type=int, default=0)
    ap.add_argument("--profile", default="")
    ap.add_argument("--profile-only", action="store_true")
    ap.add_argument("--log-file", default="")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    global LOG_PATH
    LOG_PATH = args.log_file or None

    try:
        if args.disk < 0:
            raise RuntimeError("Некорректный номер диска")
        meta, sys_number = verify_target(args.disk, args.system_disk)
        log(f"диск {args.disk}: {meta.get('FriendlyName', '')} "
            f"({meta.get('BusType', '')}), системный диск: {sys_number}")
        if args.profile_only:
            if not args.profile:
                raise RuntimeError("Не указан профиль")
            target = write_profile(args.disk, args.profile)
            if not target:
                raise RuntimeError("Не удалось записать профиль на раздел загрузки")
            emit(type="done")
            return 0
        if not os.path.isfile(args.image):
            raise RuntimeError("Файл образа не найден")
        if args.dry_run:
            emit(type="done", dry_run=True)
            return 0
        if args.sha256:
            log("проверяю SHA-256 образа…")
            actual = sha256_file(args.image)
            if actual.lower() != args.sha256.lower():
                raise RuntimeError("SHA-256 образа не совпадает — файл повреждён")
            log("SHA-256 совпадает")

        emit(type="progress", stage="clean", percent=None)
        log("очищаю диск…")
        clear_disk(args.disk)
        time.sleep(1)

        log("создаю временный том для блокировки…")
        letter = make_temp_volume(args.disk)
        log(f"том {letter}: создан, блокирую…")
        volume_handle = lock_volume(letter)
        log("том заблокирован")
        time.sleep(1)

        emit(type="progress", stage="write", bytes=0, total=args.total, percent=0)
        handle = open_physical(args.disk)
        try:
            written = write_image(handle, args.image, args.total)
        finally:
            CloseHandle(handle)
            CloseHandle(volume_handle)
        log(f"записано {written} байт")
        emit(type="progress", stage="rescan", percent=100)
        try:
            ps("Update-HostStorageCache; Get-Disk | Update-Disk | Out-Null")
        except Exception:  # noqa: BLE001
            pass
        write_profile(args.disk, args.profile)
        emit(type="done")
        return 0
    except Exception as exc:  # noqa: BLE001
        fail(str(exc))


if __name__ == "__main__":
    sys.exit(main())
