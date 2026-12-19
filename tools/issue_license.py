#!/usr/bin/env python3
"""Playerok OS — выдача офлайн-лицензии плагина.

Запускается ТОЛЬКО у продавца на ПК. В образ и репозиторий не входит.

Пример:
  python tools/issue_license.py \
      --plugin files \
      --device PLK-AB12-CD34 \
      --number 48219375 \
      --out files-PLK-AB12-CD34.license

Приватный ключ и pepper по умолчанию ищутся в ../../_private относительно
этого файла; для другого места — --key и --pepper.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

MAGIC = "PLK1"


def b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def key_for(pepper: bytes, plugin_id: str, device_id: str) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=plugin_id.encode("utf-8"),
        info=b"playerok-license-v1:" + device_id.encode("utf-8"),
    ).derive(pepper)


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    default_private = root.parent / "_private"
    ap = argparse.ArgumentParser(description="Выдать лицензию Playerok OS")
    ap.add_argument("--plugin", required=True, help="ID плагина, например files")
    ap.add_argument("--device", required=True, help="ID устройства PLK-XXXX-XXXX")
    ap.add_argument("--number", default="", help="личный номер устройства (необязательно)")
    ap.add_argument("--edition", default="standard")
    ap.add_argument("--expires", type=int, default=None,
                    help="unix-время окончания; по умолчанию бессрочно")
    ap.add_argument("--key", default=str(default_private / "license_signing.key"))
    ap.add_argument("--pepper", default=str(default_private / "license_pepper.key"))
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    key_path, pepper_path = Path(args.key), Path(args.pepper)
    if not key_path.is_file() or not pepper_path.is_file():
        print("Не найден ключ или pepper. Проверьте --key/--pepper.", file=sys.stderr)
        return 1
    try:
        private_key = Ed25519PrivateKey.from_private_bytes(key_path.read_bytes())
    except Exception as exc:  # noqa: BLE001
        print(f"Приватный ключ не прочитан: {exc}", file=sys.stderr)
        return 1
    pepper = pepper_path.read_bytes()
    if len(pepper) != 32:
        print("pepper должен быть 32 байта", file=sys.stderr)
        return 1

    claims = {
        "v": 1,
        "plugin": args.plugin,
        "device": args.device.strip().upper(),
        "number": args.number,
        "issued": int(time.time()),
        "expires": args.expires,
        "edition": args.edition,
    }
    nonce = os.urandom(12)
    plaintext = json.dumps(claims, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ciphertext = AESGCM(key_for(pepper, args.plugin, claims["device"])).encrypt(
        nonce, plaintext, None)
    nonce_s, ct_s = b64e(nonce), b64e(ciphertext)
    signature = private_key.sign(f"{MAGIC}.{nonce_s}.{ct_s}".encode("ascii"))
    license_text = f"{MAGIC}.{nonce_s}.{ct_s}.{b64e(signature)}\n"

    out = Path(args.out) if args.out else Path(
        f"{args.plugin}-{claims['device']}.license")
    out.write_text(license_text, encoding="utf-8")
    print(f"Лицензия: {out}")
    print(f"Плагин:   {args.plugin}")
    print(f"Устройство: {claims['device']}")
    print(f"Действует до: {args.expires or 'бессрочно'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
