#!/usr/bin/env python3
"""Тесты переносимости Playerok OS: Raspberry Pi, ПК и виртуальная машина.

Запуск из корня репозитория:
    python3 tools/test_platform.py          # или python tools/test_platform.py

Тесты не требуют Linux: платформа и номер устройства читают файлы через
PLAYEROK_SYSROOT, поэтому достаточно собрать фальшивый sysroot. Тесты
проверяют то, что нельзя увидеть на Windows напрямую: определение модели,
интерфейсов, датчика температуры и стабильность ID устройства.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HUB = ROOT / "build" / "hub"
PLATFORM = HUB / "platform_info.py"
IDENTITY_SCRIPT = (
    "import sys; sys.path.insert(0, %r); import device_identity, json;"
    "print(json.dumps(device_identity.read_or_create(), ensure_ascii=False))"
) % str(HUB)

FAILED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if condition:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        FAILED.append(name)


def write(path: Path, data: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data, encoding="utf-8")


def make_iface(root: Path, name: str, *, wifi: bool = False,
               carrier: str = "1", speed: str = "1000") -> None:
    base = root / "sys" / "class" / "net" / name
    (base / "device").mkdir(parents=True, exist_ok=True)
    write(base / "device" / "uevent", "DRIVER=test\n")
    if wifi:
        (base / "wireless").mkdir(parents=True, exist_ok=True)
    write(base / "type", "1\n")
    write(base / "address", "aa:bb:cc:dd:ee:01\n")
    write(base / "carrier", carrier + "\n")
    write(base / "speed", speed + "\n")


def make_thermal(root: Path, kind: str, milli: str) -> None:
    zone = root / "sys" / "class" / "thermal" / "thermal_zone0"
    zone.mkdir(parents=True, exist_ok=True)
    write(zone / "type", kind + "\n")
    write(zone / "temp", milli + "\n")


def make_pi_root(root: Path, model: str = "Raspberry Pi 5 Model B Rev 1.0",
                 serial: str = "100000001234abcd", cpu_serial: str | None = None) -> None:
    write(root / "proc" / "device-tree" / "model", model + "\x00")
    write(root / "proc" / "device-tree" / "serial-number", serial + "\x00")
    write(root / "proc" / "cpuinfo", "processor\t: 0\nSerial\t\t: %s\n" % (cpu_serial or serial))
    write(root / "proc" / "meminfo", "MemTotal:        8048000 kB\n")
    write(root / "etc" / "machine-id", "11111111111111111111111111111111\n")
    make_iface(root, "eth0")
    make_iface(root, "wlan0", wifi=True, speed="0")
    make_thermal(root, "cpu-thermal", "45678")


def make_pc_root(root: Path, *, virtual: bool = False) -> None:
    dmi = root / "sys" / "class" / "dmi" / "id"
    if virtual:
        write(dmi / "sys_vendor", "QEMU\n")
        write(dmi / "product_name", "KVM\n")
        write(dmi / "board_name", "Standard PC (Q35 + ICH9, 2009)\n")
        write(dmi / "product_uuid", "3f1c9c0e-6a1b-4f4e-9a55-8f3d2c4b5a60\n")
    else:
        write(dmi / "sys_vendor", "Dell Inc.\n")
        write(dmi / "product_name", "OptiPlex 7090\n")
        write(dmi / "board_name", "0K240Y\n")
        write(dmi / "product_uuid", "4f2d8b1c-1234-4abc-9def-001122334455\n")
        write(dmi / "board_serial", "CN1234567890\n")
    write(root / "etc" / "machine-id", "22222222222222222222222222222222\n")
    make_iface(root, "enp3s0", speed="1000")
    make_thermal(root, "x86_pkg_temp", "52125")


def run_platform(root: Path, *args: str) -> dict | str:
    env = dict(os.environ, PLAYEROK_SYSROOT=str(root))
    if not args:
        args = ("--json",)
    proc = subprocess.run([sys.executable, str(PLATFORM), *args],
                          capture_output=True, text=True, env=env, timeout=60)
    if proc.returncode != 0:
        raise RuntimeError(f"platform_info failed: {proc.stderr}")
    out = proc.stdout.strip()
    return json.loads(out) if args[0] == "--json" else out


def run_identity(root: Path, identity_dir: Path) -> dict:
    env = dict(os.environ, PLAYEROK_SYSROOT=str(root),
               PLAYEROK_IDENTITY_DIR=str(identity_dir))
    proc = subprocess.run([sys.executable, "-c", IDENTITY_SCRIPT],
                          capture_output=True, text=True, env=env, timeout=60)
    if proc.returncode != 0:
        raise RuntimeError(f"device_identity failed: {proc.stderr}")
    return json.loads(proc.stdout)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="playerok-plat-"))
    try:
        print("Raspberry Pi 5:")
        pi = tmp / "pi5"
        make_pi_root(pi)
        info = run_platform(pi)
        check("family=pi", info["family"] == "pi", info["family"])
        check("имя устройства", info["name"] == "Raspberry Pi 5 Model B", info["name"])
        check("поколение", info["pi_generation"] == "5", info["pi_generation"])
        check("wlan0 найден", info["wifi_iface"] == "wlan0", info["wifi_iface"])
        check("eth0 найден", info["ethernet_iface"] == "eth0", info["ethernet_iface"])
        check("router_capable", info["router_capable"] is True)
        check("температура 45.7", run_platform(pi, "--temp") == "45.7")
        check("нет vcgencmd", info["vcgencmd"] is False)

        print("Raspberry Pi 3 (приоритет одному источнику серийника):")
        pi3 = tmp / "pi3"
        make_pi_root(pi3, model="Raspberry Pi 3 Model B Plus Rev 1.3")
        check("Pi 3 имя", run_platform(pi3, "--name") == "Raspberry Pi 3 Model B Plus",
              run_platform(pi3, "--name"))

        print("Обычный ПК (Dell, x86_64):")
        pc = tmp / "pc"
        make_pc_root(pc)
        info = run_platform(pc)
        check("family=pc", info["family"] == "pc", info["family"])
        check("имя ПК", info["name"] == "Dell Inc. OptiPlex 7090", info["name"])
        check("ethernet=enp3s0", info["ethernet_iface"] == "enp3s0", info["ethernet_iface"])
        check("нет wifi", info["wifi"] is False)
        check("router не доступен", info["router_capable"] is False)
        check("температура ПК", run_platform(pc, "--temp") == "52.1",
              run_platform(pc, "--temp"))
        check("это не Pi", run_platform(pc, "--is-pi") == "0")

        print("Виртуальная машина (KVM):")
        vm = tmp / "vm"
        make_pc_root(vm, virtual=True)
        info = run_platform(vm)
        check("family=vm", info["family"] == "vm", info["family"])
        check("имя ВМ", info["name"] == "Виртуальная машина", info["name"])

        print("ID устройства на Pi:")
        ident_pi = tmp / "ident-pi"
        first = run_identity(pi, ident_pi)
        second = run_identity(pi, ident_pi)
        check("источник hardware", first["source"] == "hardware", first["source"])
        check("платформа pi", first["platform"] == "pi", first["platform"])
        check("ID стабилен", first["id"] == second["id"] and first["number"] == second["number"])
        check("tampered нет", first["tampered"] is False)
        # Другой серийник — другой ID (клон карты на другое устройство).
        other = tmp / "pi5-other"
        make_pi_root(other, serial="100000009999ffff")
        check("другой Pi — другой ID", run_identity(other, ident_pi)["id"] != first["id"])
        # Конфликт источников = tampered.
        bad = tmp / "pi-tampered"
        make_pi_root(bad, serial="100000001234abcd", cpu_serial="10000000deadbeef")
        check("tampered при подмене", run_identity(bad, tmp / "ident-bad")["tampered"] is True)

        print("ID устройства на ПК:")
        ident_pc = tmp / "ident-pc"
        first = run_identity(pc, ident_pc)
        second = run_identity(pc, ident_pc)
        check("источник dmi:uuid", first["source"] == "dmi:uuid", first["source"])
        check("платформа pc", first["platform"] == "pc", first["platform"])
        check("ID стабилен", first["id"] == second["id"])
        check("tampered нет (DMI не сравниваем)", first["tampered"] is False)
        # Переустановка системы: machine-id другой, DMI тот же → ID не меняется.
        write(pc / "etc" / "machine-id", "33333333333333333333333333333333\n")
        check("ID переживает переустановку",
              run_identity(pc, ident_pc)["id"] == first["id"])
        check("ВМ распознана", run_identity(vm, tmp / "ident-vm")["platform"] == "vm")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    if FAILED:
        print(f"Провалено: {len(FAILED)} — {', '.join(FAILED)}")
        return 1
    print("Все проверки пройдены.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
