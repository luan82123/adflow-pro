"""Mật khẩu, TOTP, AES-256-GCM và khoá token (file 0600 hoặc DPAPI trên Windows)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import struct
import time
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200_000)
    return base64.b64encode(salt + dk).decode("ascii")


def verify_password(password: str, stored: str) -> bool:
    try:
        raw = base64.b64decode(stored.encode("ascii"))
        salt, dk = raw[:16], raw[16:]
        calc = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200_000)
        return hmac.compare_digest(dk, calc)
    except Exception:
        return False


def _dpapi_protect(data: bytes) -> bytes | None:
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class DATA_BLOB(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        blob_in = DATA_BLOB(len(data), ctypes.create_string_buffer(data, len(data)))
        blob_out = DATA_BLOB()
        if not crypt32.CryptProtectData(
            ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
        ):
            return None
        try:
            return b"DPAPI" + ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            kernel32.LocalFree(blob_out.pbData)
    except Exception:
        return None


def _dpapi_unprotect(data: bytes) -> bytes | None:
    if os.name != "nt" or not data.startswith(b"DPAPI"):
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class DATA_BLOB(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        payload = data[5:]
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        blob_in = DATA_BLOB(len(payload), ctypes.create_string_buffer(payload, len(payload)))
        blob_out = DATA_BLOB()
        if not crypt32.CryptUnprotectData(
            ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
        ):
            return None
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            kernel32.LocalFree(blob_out.pbData)
    except Exception:
        return None


def load_or_create_token_key(path: Path, env_b64: str = "") -> bytes:
    if env_b64:
        key = base64.b64decode(env_b64)
        if len(key) != 32:
            raise ValueError("ADFLOW_TOKEN_KEY phải là 32 byte, mã hoá base64.")
        return key
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        blob = path.read_bytes()
        if blob.startswith(b"DPAPI"):
            raw = _dpapi_unprotect(blob)
            if raw and len(raw) == 32:
                return raw
            raise ValueError("Không giải mã được khoá token bằng DPAPI.")
        if blob.startswith(b"RAW1") and len(blob) == 4 + 32:
            return blob[4:]
        if len(blob) == 32:
            return blob
        raise ValueError("File khoá token không hợp lệ.")
    key = AESGCM.generate_key(bit_length=256)
    protected = _dpapi_protect(key)
    path.write_bytes(protected if protected else b"RAW1" + key)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return key


def encrypt(key: bytes, plaintext: str) -> str:
    aes = AESGCM(key)
    nonce = os.urandom(12)
    ct = aes.encrypt(nonce, plaintext.encode("utf-8"), None)
    return base64.b64encode(nonce + ct).decode("ascii")


def decrypt(key: bytes, token: str) -> str:
    raw = base64.b64decode(token.encode("ascii"))
    nonce, ct = raw[:12], raw[12:]
    return AESGCM(key).decrypt(nonce, ct, None).decode("utf-8")


def totp_now(secret: str, at: int | None = None, step: int = 30, digits: int = 6) -> str:
    key = base64.b32decode(secret.upper() + "=" * ((8 - len(secret) % 8) % 8), casefold=True)
    counter = int((at if at is not None else time.time()) // step)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(code % (10**digits)).zfill(digits)


def otpauth_uri(email: str, secret: str) -> str:
    from urllib.parse import quote

    label = quote(f"AdFlow:{email}")
    return f"otpauth://totp/{label}?secret={secret}&issuer=AdFlow&algorithm=SHA1&digits=6&period=30"


def qr_svg(text: str) -> str:
    """Mã QR vẽ bằng SVG, không gọi mạng."""
    import qrcodegen

    qr = qrcodegen.QrCode.encode_text(text, qrcodegen.QrCode.Ecc.MEDIUM)
    size = qr.get_size()
    box = size + 4
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {box} {box}" width="180" height="180" role="img" aria-label="Mã QR 2FA">',
        f'<rect width="{box}" height="{box}" fill="#ffffff"/>',
    ]
    for y in range(size):
        for x in range(size):
            if qr.get_module(x, y):
                parts.append(f'<rect x="{x + 2}" y="{y + 2}" width="1" height="1" fill="#161823"/>')
    parts.append("</svg>")
    return "".join(parts)


def totp_verify(secret: str, code: str, window: int = 1) -> bool:
    if not code or not secret:
        return False
    now = int(time.time())
    code = code.strip().replace(" ", "")
    for drift in range(-window, window + 1):
        if hmac.compare_digest(totp_now(secret, now + drift * 30), code):
            return True
    return False


def new_totp_secret() -> str:
    return base64.b32encode(os.urandom(20)).decode("ascii").rstrip("=")
