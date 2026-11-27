"""Giấy phép Ed25519, kiểm tra offline. check_license() không bao giờ trả về True cố định."""

from __future__ import annotations

import base64
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key

PREFIX = "adflow1"

# Khoá công khai sản xuất, nhúng cứng. ADFLOW_LICENSE_PUBLIC_KEY không được thay khoá này.
# Khoá riêng nằm trên máy người bán, không có trong repo.
EMBEDDED_PUBLIC_KEY_PEM = """-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAYyYFd8PkAvulHFbfi69mF5pCewVHdAKTRy2HrsUy/0E=
-----END PUBLIC KEY-----"""


def embedded_public_key() -> Ed25519PublicKey:
    key = load_pem_public_key(EMBEDDED_PUBLIC_KEY_PEM.encode("utf-8"))
    if not isinstance(key, Ed25519PublicKey):
        raise TypeError("Khoá giấy phép nhúng không phải Ed25519.")
    return key


def dev_public_key() -> Ed25519PublicKey | None:
    """Khoá dev chỉ để mock nhận giấy phép demo. Sandbox và Live không gọi hàm này."""
    from appconfig import resource_root

    return load_public_key(resource_root() / "keys" / "dev_public.pem")

# Gói cộng dồn. max_ad_accounts = 0 nghĩa là không giới hạn.
TIER_FEATURES: dict[str, list[str]] = {
    "basic": ["oauth", "accounts", "bulk", "wizard", "guard", "log"],
    "pro": [
        "oauth",
        "accounts",
        "bulk",
        "wizard",
        "templates",
        "unlimited_accounts",
        "bulk_edit",
        "multi_create",
        "dashboard_plus",
        "reports",
        "dayparting_presets",
        "guard",
        "log",
    ],
    "agency": [
        "oauth",
        "accounts",
        "bulk",
        "wizard",
        "templates",
        "unlimited_accounts",
        "asset_share",
        "roles",
        "bulk_edit",
        "multi_create",
        "dashboard_plus",
        "reports",
        "dayparting_presets",
        "alerts",
        "guard",
        "log",
    ],
    "ai": [
        "oauth",
        "accounts",
        "bulk",
        "wizard",
        "templates",
        "unlimited_accounts",
        "asset_share",
        "roles",
        "monitor",
        "bulk_edit",
        "multi_create",
        "dashboard_plus",
        "reports",
        "dayparting_presets",
        "alerts",
        "guard",
        "log",
    ],
}

TIER_ACCOUNT_CAP = {"basic": 5, "pro": 0, "agency": 0, "ai": 0}

# Nav keys in base.html. settings stays open on every tier (App ID, redirect, minimums).
NAV_FEATURES = {
    "accounts": "accounts",
    "templates": "templates",
    "jobs": "bulk",
    "assets": "asset_share",
    "monitor": "monitor",
    "campaigns": "bulk_edit",
    "reports": "reports",
}


def locked_features(lic) -> set[str]:
    """Keys the sidenav should lock. Empty when the signed tier includes the feature."""
    if lic is None or not getattr(lic, "valid", False):
        return set(NAV_FEATURES) | {"bulk_edit"}
    locked = {key for key, feature in NAV_FEATURES.items() if not lic.allows(feature)}
    if not lic.allows("bulk_edit"):
        locked.add("bulk_edit")
    return locked


@dataclass
class LicenseResult:
    valid: bool
    reason: str = ""
    tier: str = ""
    customer: str = ""
    features: set[str] = field(default_factory=set)
    max_ad_accounts: int = 0
    exp: int = 0
    installation_id: str = ""
    raw: dict = field(default_factory=dict)

    def allows(self, feature: str) -> bool:
        return self.valid and feature in self.features

    @property
    def unlimited_accounts(self) -> bool:
        return self.valid and (self.max_ad_accounts == 0 or "unlimited_accounts" in self.features)


def canonical_payload(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def b64u_decode(data: str) -> bytes:
    pad = "=" * ((4 - len(data) % 4) % 4)
    return base64.urlsafe_b64decode(data + pad)


def load_public_key(path: Path) -> Ed25519PublicKey | None:
    if not path or not Path(path).exists():
        return None
    try:
        key = load_pem_public_key(Path(path).read_bytes())
    except ValueError:
        logging.getLogger("adflow").warning("Không đọc được khoá công khai %s.", Path(path).name)
        return None
    if not isinstance(key, Ed25519PublicKey):
        return None
    return key


def issue_token(private_key, payload: dict) -> str:
    body = canonical_payload(payload)
    sig = private_key.sign(body)
    return f"{PREFIX}.{b64u_encode(body)}.{b64u_encode(sig)}"


def check_license(
    token: str | None,
    public_key: Ed25519PublicKey | None,
    *,
    installation_id: str = "",
    now: int | None = None,
    require_installation_id: bool = False,
    sold_binding: bool = False,
) -> LicenseResult:
    """Xác minh chữ ký. Token rỗng, sửa payload, hoặc hết hạn đều không hợp lệ."""
    now = int(time.time() if now is None else now)
    if not token or not str(token).strip():
        return LicenseResult(False, "Chưa có giấy phép.")
    if public_key is None:
        return LicenseResult(False, "Thiếu khoá công khai để kiểm tra giấy phép.")
    parts = str(token).strip().split(".")
    if len(parts) != 3 or parts[0] != PREFIX:
        return LicenseResult(False, "Định dạng giấy phép không đúng.")
    try:
        body = b64u_decode(parts[1])
        sig = b64u_decode(parts[2])
        public_key.verify(sig, body)
        payload = json.loads(body.decode("utf-8"))
    except Exception:
        return LicenseResult(False, "Chữ ký giấy phép không hợp lệ.")
    exp = int(payload.get("exp") or 0)
    if exp and exp < now:
        return LicenseResult(False, "Giấy phép đã hết hạn.", raw=payload, exp=exp)
    bound = str(payload.get("installation_id") or "")
    if not bound and sold_binding:
        return LicenseResult(False, "Giấy phép bán phải gắn với máy cài đặt này.", raw=payload)
    if require_installation_id and not bound:
        return LicenseResult(False, "License demo chỉ dùng ở chế độ mock.", raw=payload)
    if bound and installation_id and bound != installation_id:
        return LicenseResult(False, "Giấy phép không khớp máy cài đặt này.", raw=payload)
    tier = str(payload.get("tier") or "")
    tier_features = set(TIER_FEATURES.get(tier, []))
    features = set(payload.get("features") or []) | tier_features
    cap = payload.get("max_ad_accounts")
    if cap is None:
        cap = TIER_ACCOUNT_CAP.get(tier, 0)
    return LicenseResult(
        True,
        "Hợp lệ",
        tier=tier,
        customer=str(payload.get("customer") or ""),
        features=features,
        max_ad_accounts=int(cap),
        exp=exp,
        installation_id=bound,
        raw=payload,
    )


def features_for_tier(tier: str) -> list[str]:
    if tier not in TIER_FEATURES:
        raise ValueError(f"Gói không tồn tại: {tier}")
    return list(TIER_FEATURES[tier])
