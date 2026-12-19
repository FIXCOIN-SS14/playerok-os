"""Playerok OS — офлайн-лицензии плагинов (вариант A).

Лицензия привязана к аппаратному ID устройства и зашифрована:
  ключ = HKDF-SHA256(pepper, salt=plugin_id, info=device_id)
  шифр = AES-256-GCM
  подпись = Ed25519 (приватный ключ только у продавца)

Формат файла: PLK1.<nonce>.<ciphertext>.<signature> (base64url).
Пользователь не может изменить ID в лицензии: подпись и шифрование
привязаны к аппаратному ID, который вычисляется при каждом запуске.
"""
from __future__ import annotations

import base64
import json
import os
import time
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

import device_identity

# Публичный ключ продавца. Приватный ключ — только в _private у продавца.
LICENSE_PUBKEY = bytes.fromhex(os.environ.get(
    "PLAYEROK_LICENSE_PUBKEY",
    "717060e0b2e0c90bad1798661247bbe013908ab89c6d72e1fbadc84ff5eafc9a",
))

HUB_DIR = Path(os.environ.get("PLAYEROK_HUB_CFG", "/etc/playerok-hub"))
# Pepper шифрования НЕ хранится в репозитории. На устройстве он лежит в
# /etc/playerok-hub/license_pepper (600), при сборке передаётся через env.
PEPPER_FILE = HUB_DIR / "license_pepper"
LICENSE_DIR = HUB_DIR / "licenses"
MAGIC = "PLK1"
MAX_LICENSE_BYTES = 16 * 1024


class LicenseError(RuntimeError):
    pass


def _pepper() -> bytes:
    raw = os.environ.get("PLAYEROK_LICENSE_PEPPER", "").strip()
    if raw:
        try:
            value = bytes.fromhex(raw)
        except ValueError as exc:
            raise LicenseError("некорректный PLAYEROK_LICENSE_PEPPER") from exc
        if len(value) == 32:
            return value
    try:
        value = PEPPER_FILE.read_bytes()
    except OSError as exc:
        raise LicenseError("license pepper не настроен") from exc
    if len(value) != 32:
        raise LicenseError("license pepper повреждён")
    return value


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    try:
        return base64.urlsafe_b64decode(text + pad)
    except Exception as exc:  # noqa: BLE001
        raise LicenseError("повреждённая лицензия") from exc


def _key(plugin_id: str, device_id: str) -> bytes:
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=plugin_id.encode("utf-8"),
        info=b"playerok-license-v1:" + device_id.encode("utf-8"),
    )
    return hkdf.derive(_pepper())


def _public_key() -> Ed25519PublicKey:
    return Ed25519PublicKey.from_public_bytes(LICENSE_PUBKEY)


def _device() -> dict:
    return device_identity.read_or_create()


def _signed_bytes(nonce: str, ciphertext: str) -> bytes:
    return f"{MAGIC}.{nonce}.{ciphertext}".encode("ascii")


def issue_license(plugin_id: str, device_id: str, number: str = "",
                  edition: str = "standard", expires: int | None = None,
                  private_key=None) -> str:
    """Собрать лицензию. Используется только утилитой продавца, не в образе."""
    claims = {
        "v": 1,
        "plugin": plugin_id,
        "device": device_id,
        "number": number,
        "issued": int(time.time()),
        "expires": expires,
        "edition": edition,
    }
    nonce = os.urandom(12)
    plaintext = json.dumps(claims, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ciphertext = AESGCM(_key(plugin_id, device_id)).encrypt(nonce, plaintext, None)
    nonce_s, ct_s = _b64e(nonce), _b64e(ciphertext)
    signature = private_key.sign(_signed_bytes(nonce_s, ct_s))
    return f"{MAGIC}.{nonce_s}.{ct_s}.{_b64e(signature)}"


def parse_license(plugin_id: str, text: str) -> dict:
    text = (text or "").strip()
    if not text:
        raise LicenseError("лицензия не установлена")
    if len(text.encode("utf-8")) > MAX_LICENSE_BYTES:
        raise LicenseError("файл лицензии слишком большой")
    parts = text.split(".")
    if len(parts) != 4 or parts[0] != MAGIC:
        raise LicenseError("неверный формат лицензии")
    _, nonce_s, ct_s, sig_s = parts
    try:
        _public_key().verify(_b64d(sig_s), _signed_bytes(nonce_s, ct_s))
    except InvalidSignature as exc:
        raise LicenseError("подпись лицензии неверна") from exc
    except Exception as exc:  # noqa: BLE001
        raise LicenseError("не удалось проверить подпись") from exc

    device = _device()
    if device.get("tampered"):
        raise LicenseError("аппаратный ID устройства не совпадает с источниками")
    try:
        plaintext = AESGCM(_key(plugin_id, device.get("id", ""))).decrypt(
            _b64d(nonce_s), _b64d(ct_s), None)
    except Exception as exc:  # noqa: BLE001
        raise LicenseError("лицензия выдана для другого устройства") from exc

    try:
        claims = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise LicenseError("повреждённые данные лицензии") from exc
    if not isinstance(claims, dict):
        raise LicenseError("повреждённые данные лицензии")

    if str(claims.get("plugin")) != plugin_id:
        raise LicenseError("лицензия выдана для другого плагина")
    if str(claims.get("device")) != str(device.get("id")):
        raise LicenseError("лицензия выдана для другого устройства")
    expires = claims.get("expires")
    if expires is not None:
        try:
            if int(time.time()) > int(expires):
                raise LicenseError("срок действия лицензии истёк")
        except (TypeError, ValueError) as exc:
            raise LicenseError("некорректный срок действия") from exc
    return claims


def path_for(plugin_id: str) -> Path:
    return LICENSE_DIR / f"{plugin_id}.license"


def read_license(plugin_id: str) -> str:
    try:
        return path_for(plugin_id).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def status(plugin_id: str, required: bool = True) -> dict:
    text = read_license(plugin_id)
    if not text:
        return {"required": required, "valid": False,
                "state": "missing", "message": "Лицензия не установлена"}
    try:
        claims = parse_license(plugin_id, text)
    except LicenseError as exc:
        return {"required": required, "valid": False,
                "state": "invalid", "message": str(exc)}
    return {
        "required": required,
        "valid": True,
        "state": "valid",
        "message": "Лицензия активна",
        "device": claims.get("device"),
        "edition": claims.get("edition"),
        "expires": claims.get("expires"),
    }


def store(plugin_id: str, text: str) -> dict:
    claims = parse_license(plugin_id, text)
    LICENSE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(LICENSE_DIR, 0o700)
    except OSError:
        pass
    target = path_for(plugin_id)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(text.strip() + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, target)
    return {"ok": True, "plugin": plugin_id,
            "device": claims.get("device"), "claims": claims}


def remove(plugin_id: str) -> None:
    try:
        path_for(plugin_id).unlink()
    except FileNotFoundError:
        pass


def device_block() -> dict:
    device = _device()
    return {
        "id": device.get("id", ""),
        "number": device.get("number", ""),
        "tampered": bool(device.get("tampered")),
    }
