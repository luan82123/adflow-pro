"""Máy khách cho token broker. Không ghi token, auth_code, secret hay khoá ra log.

Gói seal (cùng broker/src/seal.ts):

- ECDH P-256, shared secret là toạ độ X 32 byte.
- HKDF-SHA256, salt UTF-8 ``adflow-broker-v1``, info = AAD.
- AES-256-GCM, IV 12 byte, tag 128 bit nối sau ciphertext.
- AAD = UTF-8 ``nonce + "|" + installation_id`` (nonce là chuỗi b64u).
- Blob canonical ``{ct, epk, iv, v}`` rồi b64u. ``epk`` là điểm P-256 uncompressed.
- Chữ ký Ed25519 trên UTF-8 ``r + "." + nonce``.
"""

from __future__ import annotations

import base64
import json
import os
import re
import socket
import urllib.error
import urllib.request
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
    load_der_private_key,
    load_pem_public_key,
)

from license import b64u_decode, b64u_encode, canonical_payload

SEAL_SALT = b"adflow-broker-v1"
START_TIMEOUT = 15.0
_SEALED = re.compile(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$")


class BrokerError(Exception):
    """Lỗi đã redact. Message không chứa token, secret hay URL."""

    def __init__(self, message: str, code: str = "broker") -> None:
        super().__init__(message)
        self.code = code


def aad_bytes(nonce: str, installation_id: str) -> bytes:
    return f"{nonce}|{installation_id}".encode("utf-8")


def new_exe_key() -> tuple[bytes, bytes, str]:
    """Khoá ECDH tạm. Trả (PKCS8 DER, điểm uncompressed, nonce b64u ≥ 16 byte)."""
    private = ec.generate_private_key(ec.SECP256R1())
    der = private.private_bytes(Encoding.DER, PrivateFormat.PKCS8, NoEncryption())
    pub = private.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    nonce = b64u_encode(os.urandom(32))
    return der, pub, nonce


def _shared(private, peer_uncompressed: bytes) -> bytes:
    peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), peer_uncompressed)
    return private.exchange(ec.ECDH(), peer)


def _hkdf(shared: bytes, info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=SEAL_SALT, info=info).derive(shared)


def seal(
    payload: dict,
    exe_pub: bytes,
    signing_key: Ed25519PrivateKey,
    *,
    iv: bytes | None = None,
    ephemeral: ec.EllipticCurvePrivateKey | None = None,
    aad_iid: str | None = None,
) -> tuple[str, str, str]:
    if len(exe_pub) != 65 or exe_pub[0] != 4:
        raise BrokerError("Khoá máy không hợp lệ.")
    if ephemeral is None:
        ephemeral = ec.generate_private_key(ec.SECP256R1())
    if iv is None:
        iv = os.urandom(12)
    if len(iv) != 12:
        raise BrokerError("Không tạo được gói token.")
    nonce = str(payload.get("nonce") or "")
    iid = aad_iid if aad_iid is not None else str(payload.get("iid") or "")
    info = aad_bytes(nonce, iid)
    key = _hkdf(_shared(ephemeral, exe_pub), info)
    ciphertext = AESGCM(key).encrypt(iv, canonical_payload(payload), info)
    epk = ephemeral.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    blob = {"ct": b64u_encode(ciphertext), "epk": b64u_encode(epk), "iv": b64u_encode(iv), "v": 1}
    token_r = b64u_encode(canonical_payload(blob))
    signature = signing_key.sign(f"{token_r}.{nonce}".encode("utf-8"))
    return token_r, b64u_encode(signature), nonce


def signature_ok(token_r: str, signature: str, nonce: str, public_pem: str) -> bool:
    try:
        public = load_pem_public_key(public_pem.encode("utf-8"))
        if not isinstance(public, Ed25519PublicKey):
            return False
        public.verify(b64u_decode(signature), f"{token_r}.{nonce}".encode("utf-8"))
    except Exception:
        return False
    return True


def open_sealed(token_r: str, signature: str, nonce: str, public_pem: str, exe_pkcs8: bytes, installation_id: str) -> dict:
    try:
        public = load_pem_public_key(public_pem.encode("utf-8"))
    except ValueError as exc:
        raise BrokerError("Chữ ký không hợp lệ.") from exc
    if not isinstance(public, Ed25519PublicKey):
        raise BrokerError("Chữ ký không hợp lệ.")
    try:
        public.verify(b64u_decode(signature), f"{token_r}.{nonce}".encode("utf-8"))
    except Exception as exc:
        raise BrokerError("Chữ ký không hợp lệ.") from exc
    try:
        blob = json.loads(b64u_decode(token_r))
        epk = b64u_decode(str(blob["epk"]))
        iv = b64u_decode(str(blob["iv"]))
        ciphertext = b64u_decode(str(blob["ct"]))
        private = load_der_private_key(exe_pkcs8, password=None)
        info = aad_bytes(nonce, installation_id)
        key = _hkdf(_shared(private, epk), info)
        payload = json.loads(AESGCM(key).decrypt(iv, ciphertext, info))
    except BrokerError:
        raise
    except Exception as exc:
        raise BrokerError("Không giải được token.") from exc
    if not isinstance(payload, dict):
        raise BrokerError("Không giải được token.")
    if str(payload.get("nonce") or "") != nonce:
        raise BrokerError("Không giải được token.")
    if str(payload.get("iid") or "") != installation_id:
        raise BrokerError("Phiên không khớp máy này.", "install")
    return payload


def split_sealed(text: str) -> tuple[str, str, str] | None:
    raw = (text or "").strip()
    if not _SEALED.match(raw):
        return None
    left, sig, nonce = raw.split(".")
    return left, sig, nonce


def _user_agent() -> str:
    try:
        from version import APP_VERSION
    except Exception:  # pragma: no cover
        APP_VERSION = "dev"
    # Cloudflare chặn UA mặc định "Python-urllib" trước khi tới Worker (lỗi 1010). Luôn gửi UA của app.
    return f"AdFlowPro/{APP_VERSION}"


def _read_json(url: str, body: dict, timeout: float) -> dict:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": _user_agent()},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            status = resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        status = exc.code
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
        raise BrokerError("Không kết nối được máy chủ AdFlow. Thử lại sau.") from exc
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BrokerError("Máy chủ AdFlow trả về dữ liệu không đọc được.") from exc
    if status == 429:
        raise BrokerError("AdFlow đang bận. Thử lại sau một phút.")
    if status >= 400 or not isinstance(payload, dict):
        code = ""
        if isinstance(payload, dict):
            code = str(payload.get("error") or payload.get("error_code") or payload.get("title") or "")
        hint = {"license": " Giấy phép chưa hợp lệ trên máy chủ: kích hoạt lại key ở Gói & bản quyền.",
                "app_id": " Máy chủ chưa cấu hình app TikTok. Liên hệ người bán."}.get(code, "")
        detail = re.sub(r"[^\w .:-]", "", code)[:60] or "không rõ"
        raise BrokerError(f"Máy chủ AdFlow từ chối yêu cầu kết nối (HTTP {status}, {detail}).{hint}")
    return payload


def broker_start(base: str, body: dict, timeout: float = START_TIMEOUT) -> str:
    payload = _read_json(base.rstrip("/") + "/oauth/start", body, timeout)
    url = str(payload.get("authorize_url") or "")
    if not url.startswith(("https://", "http://127.0.0.1:", "http://localhost:")):
        raise BrokerError("Máy chủ AdFlow không trả địa chỉ đăng nhập.")
    return url


ACTIVATE_ERRORS = {
    "key_format": "Key không đúng dạng. Key có dạng ADFLOW-XXXX-XXXX-XXXX.",
    "key_unknown": "Key không tồn tại. Kiểm tra lại từng ký tự.",
    "key_used": "Key này đã kích hoạt trên máy khác. Liên hệ người bán để chuyển máy.",
    "key_revoked": "Key đã bị thu hồi. Liên hệ người bán.",
    "key_expired": "Key đã hết hạn. Liên hệ người bán để gia hạn.",
    "not_configured": "Máy chủ kích hoạt chưa sẵn sàng. Liên hệ người bán.",
    "rate_limited": "Nhập sai quá nhiều lần. Thử lại sau một phút.",
    "email_invalid": "Nhập email của bạn để kích hoạt (dạng ten@gmail.com).",
}

EMAIL_RE = re.compile(r"^[^\s@<>\"',;]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$")


def normalize_email(text: str) -> str:
    email = str(text or "").strip().lower()
    return email if len(email) <= 254 and EMAIL_RE.match(email) else ""

SHORT_KEY = re.compile(r"^ADFLOW(-[A-HJ-NP-Z2-9]{4}){3}$")


def normalize_short_key(text: str) -> str:
    raw = re.sub(r"[\u2010-\u2015]", "-", str(text or "").upper())
    return re.sub(r"[\s_]+", "", raw)


def is_short_key(text: str) -> bool:
    return bool(SHORT_KEY.match(normalize_short_key(text)))


def broker_activate(base: str, key: str, installation_id: str, email: str = "", timeout: float = START_TIMEOUT) -> str:
    """Đổi key bán sẵn lấy license adflow1 gắn với máy này. Trả token hoặc BrokerError (thông báo tiếng Việt)."""
    url = base.rstrip("/") + "/license/activate"
    data = json.dumps(
        {"key": normalize_short_key(key), "installation_id": installation_id, "email": normalize_email(email)}
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": _user_agent()},
        method="POST",
    )
    status = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            status = resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        status = exc.code
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
        raise BrokerError("Không kết nối được máy chủ kích hoạt AdFlow. Kiểm tra mạng rồi thử lại.") from exc
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BrokerError(f"Máy chủ kích hoạt trả về dữ liệu không đọc được (HTTP {status}).") from exc
    if not isinstance(payload, dict):
        raise BrokerError(f"Máy chủ kích hoạt trả về dữ liệu không đọc được (HTTP {status}).")
    if payload.get("ok") and str(payload.get("license") or "").startswith("adflow1."):
        return str(payload["license"])
    code = str(payload.get("error") or payload.get("error_code") or payload.get("title") or "")
    if code in ACTIVATE_ERRORS:
        raise BrokerError(ACTIVATE_ERRORS[code], code)
    detail = re.sub(r"[^\w .:-]", "", code)[:60] or "không rõ"
    raise BrokerError(f"Kích hoạt chưa thành công (HTTP {status}, {detail}). Gửi dòng này cho người bán.", code or "activate")


SELLER_CONTACT = "Liên hệ người bán qua Zalo 0775434989."

ACCOUNT_ERRORS = {
    "bad_credentials": "Email hoặc mật khẩu tài khoản AdFlow không đúng.",
    "no_plan": "Tài khoản chưa có gói. Liên hệ người bán để kích hoạt gói.",
    "expired": "Gói của tài khoản đã hết hạn. Liên hệ người bán để gia hạn.",
    "disabled": "Tài khoản AdFlow đang bị khoá. Liên hệ người bán.",
    "device_limit": "Tài khoản đã dùng đủ số máy. Vào trang tài khoản AdFlow, gỡ máy cũ rồi đăng nhập lại.",
    "device_removed": "Máy này đã bị gỡ khỏi tài khoản AdFlow. Đăng nhập lại tài khoản.",
    "rate_limited": "Thử quá nhiều lần. Đợi một phút rồi thử lại.",
    "not_configured": "Máy chủ tài khoản AdFlow chưa sẵn sàng. Liên hệ người bán.",
    "bad_request": "Yêu cầu không hợp lệ. Cập nhật AdFlow lên bản mới nhất.",
    "email_invalid": "Email không hợp lệ.",
    "email_taken": "Email này đã có tài khoản. Chuyển sang Đăng nhập.",
    "password_weak": "Mật khẩu chưa đủ mạnh.",
}

V2_STATUSES = ("active", "no_plan", "expired", "disabled")


def _v2_result(status: int, payload: dict) -> dict:
    """Kết quả V2: {status, email, tier, plan_exp, contact, refresh?, license?}. Lỗi → BrokerError tiếng Việt."""
    if payload.get("ok") and payload.get("status") in V2_STATUSES:
        if payload["status"] == "active" and not str(payload.get("license") or "").startswith("adflow1."):
            raise BrokerError("Máy chủ tài khoản chưa trả license. Liên hệ người bán.", "not_configured")
        return payload
    code = str(payload.get("error") or "")
    if code == "password_weak" and payload.get("message"):
        raise BrokerError(str(payload["message"])[:200], code)
    message = ACCOUNT_ERRORS.get(code)
    if message:
        if code in ("disabled", "device_limit"):
            contact = str(payload.get("contact") or "").strip()[:200] or SELLER_CONTACT
            message = message.split(" Liên hệ người bán", 1)[0] + " " + contact
        raise BrokerError(message, code)
    detail = re.sub(r"[^\w .:-]", "", code)[:60] or "không rõ"
    raise BrokerError(f"Máy chủ tài khoản chưa xử lý được (HTTP {status}, {detail}).", code or "account")


def v2_register(base: str, email: str, password: str, again: str, name: str, phone: str, installation_id: str, device_label: str = "", timeout: float = START_TIMEOUT) -> dict:
    status, payload = _post_json(
        base.rstrip("/") + "/v2/app/register",
        {
            "email": normalize_email(email) or str(email or "")[:254],
            "password": str(password or "")[:200],
            "again": str(again or "")[:200],
            "name": str(name or "")[:100],
            "phone": str(phone or "")[:30],
            "installation_id": installation_id,
            "device_label": str(device_label or "")[:80],
        },
        timeout,
    )
    return _v2_result(status, payload)


def v2_login(base: str, email: str, password: str, installation_id: str, device_label: str = "", timeout: float = START_TIMEOUT) -> dict:
    status, payload = _post_json(
        base.rstrip("/") + "/v2/app/login",
        {"email": normalize_email(email), "password": str(password or "")[:200], "installation_id": installation_id, "device_label": str(device_label or "")[:80]},
        timeout,
    )
    return _v2_result(status, payload)


def v2_refresh(base: str, installation_id: str, refresh: str, timeout: float = START_TIMEOUT) -> dict:
    status, payload = _post_json(base.rstrip("/") + "/v2/app/refresh", {"installation_id": installation_id, "refresh": refresh}, timeout)
    return _v2_result(status, payload)


def _post_json(url: str, body: dict, timeout: float) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": _user_agent()},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw, status = resp.read(), resp.status
    except urllib.error.HTTPError as exc:
        raw, status = exc.read(), exc.code
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
        raise BrokerError("Không kết nối được máy chủ AdFlow. Kiểm tra mạng rồi thử lại.", "network") from exc
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BrokerError(f"Máy chủ AdFlow trả về dữ liệu không đọc được (HTTP {status}).") from exc
    if not isinstance(payload, dict):
        raise BrokerError(f"Máy chủ AdFlow trả về dữ liệu không đọc được (HTTP {status}).")
    return status, payload


def _account_result(status: int, payload: dict) -> dict:
    if payload.get("ok") and str(payload.get("license") or "").startswith("adflow1."):
        return payload
    code = str(payload.get("error") or "")
    message = ACCOUNT_ERRORS.get(code)
    if message:
        contact = str(payload.get("contact") or "").strip()[:200] or SELLER_CONTACT
        if code in ("no_plan", "expired", "disabled"):
            message = message.split(" Liên hệ người bán", 1)[0] + " " + contact
        raise BrokerError(message, code)
    detail = re.sub(r"[^\w .:-]", "", code)[:60] or "không rõ"
    raise BrokerError(f"Đăng nhập tài khoản chưa thành công (HTTP {status}, {detail}).", code or "account")


def account_login(base: str, email: str, password: str, installation_id: str, device_label: str = "", timeout: float = START_TIMEOUT) -> dict:
    """Đăng nhập tài khoản AdFlow online. Trả {license, refresh, tier, exp, plan_exp, email} hoặc BrokerError."""
    status, payload = _post_json(
        base.rstrip("/") + "/account/app-login",
        {
            "email": normalize_email(email),
            "password": str(password or "")[:200],
            "installation_id": installation_id,
            "device_label": str(device_label or "")[:80],
        },
        timeout,
    )
    result = _account_result(status, payload)
    if not str(result.get("refresh") or ""):
        raise BrokerError("Máy chủ AdFlow không trả mã làm mới. Liên hệ người bán.", "account")
    return result


def account_refresh(base: str, installation_id: str, refresh: str, timeout: float = START_TIMEOUT) -> dict:
    """Lấy license mới cho máy đã đăng nhập (gia hạn/đổi gói trên web có hiệu lực mà không cần nhập lại)."""
    status, payload = _post_json(
        base.rstrip("/") + "/account/app-refresh", {"installation_id": installation_id, "refresh": refresh}, timeout
    )
    return _account_result(status, payload)


def send_report(base: str, body: dict, timeout: float = START_TIMEOUT) -> int:
    """Gửi báo lỗi (nhật ký đã xoá token) lên máy chủ AdFlow. Trả số báo lỗi."""
    status, payload = _post_json(base.rstrip("/") + "/app/report", body, timeout)
    if status == 429:
        raise BrokerError("Vừa gửi báo lỗi rồi. Chờ 1 phút rồi gửi lại.", "rate_limited")
    if not payload.get("ok"):
        raise BrokerError(f"Máy chủ chưa nhận báo lỗi (HTTP {status}).", str(payload.get("error") or "report"))
    return int(payload.get("id") or 0)


def latest_release(base: str, timeout: float = 10.0) -> dict:
    """{version, url, notes} người bán đặt ở trang admin «Bản mới». Lỗi mạng → BrokerError."""
    req = urllib.request.Request(
        base.rstrip("/") + "/app/latest", headers={"Accept": "application/json", "User-Agent": _user_agent()}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, socket.timeout, OSError, ValueError) as exc:
        raise BrokerError("Không kiểm tra được bản mới.", "network") from exc
    if not isinstance(payload, dict):
        return {}
    url = str(payload.get("url") or "")
    return {
        "version": re.sub(r"[^0-9A-Za-z.+_-]", "", str(payload.get("version") or ""))[:40],
        "url": url[:500] if url.startswith("https://") else "",
        "notes": str(payload.get("notes") or "")[:500],
        "sha256": sha if re.fullmatch(r"[0-9a-f]{64}", sha := str(payload.get("sha256") or "").strip().lower()) else "",
    }


def broker_revoke(base: str, body: dict, timeout: float = START_TIMEOUT) -> dict[str, Any]:
    payload = _read_json(base.rstrip("/") + "/token/revoke", body, timeout)
    if not payload.get("ok"):
        raise BrokerError("Thu hồi token chưa thành công.")
    return payload


def pkcs8_b64(der: bytes) -> str:
    return base64.b64encode(der).decode("ascii")
