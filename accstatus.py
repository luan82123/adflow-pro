"""QL-32: nhóm trạng thái tài khoản quảng cáo theo enum của TikTok /advertiser/info/.

Nguồn: https://business-api.tiktok.com/portal/docs/enumerations-appendix/v1.3 (Advertiser status).
Không suy ra từ số dư. Trạng thái rỗng hoặc lạ là «Chưa rõ», không tính là đang hoạt động.
"""

from __future__ import annotations

ACTIVE = "active"
LIMITED = "limited"
DEAD = "dead"
PENDING = "pending"
UNKNOWN = "unknown"

GROUP_ORDER = (ACTIVE, LIMITED, DEAD, PENDING, UNKNOWN)

LABELS = {
    ACTIVE: "Hoạt động",
    LIMITED: "Hạn chế",
    DEAD: "Die",
    PENDING: "Chờ duyệt",
    UNKNOWN: "Chưa rõ",
}

HINTS = {
    ACTIVE: "Tài khoản đang hoạt động.",
    LIMITED: "TikTok đang hạn chế tài khoản này (STATUS_LIMIT). Vẫn sửa được, nhưng nên kiểm tra trên Ads Manager.",
    DEAD: "Tài khoản đã đóng hoặc không được duyệt. Không bật được chiến dịch.",
    PENDING: "Tài khoản đang chờ TikTok duyệt.",
    UNKNOWN: "Chưa đọc được trạng thái từ TikTok.",
}

_CODES = {
    "STATUS_ENABLE": ACTIVE,
    "STATUS_LIMIT": LIMITED,
    "STATUS_DISABLE": DEAD,
    "STATUS_CONFIRM_FAIL": DEAD,
    "STATUS_CONFIRM_FAIL_END": DEAD,
    "STATUS_CONFIRM_MODIFY_FAIL": DEAD,
    "STATUS_PENDING_CONFIRM": PENDING,
    "STATUS_PENDING_VERIFIED": PENDING,
    "STATUS_PENDING_CONFIRM_MODIFY": PENDING,
    "STATUS_WAIT_FOR_BPM_AUDIT": PENDING,
    "STATUS_WAIT_FOR_PUBLIC_AUTH": PENDING,
    "STATUS_SELF_SERVICE_UNAUDITED": PENDING,
    "STATUS_CONTRACT_PENDING": PENDING,
}


def group(code: str | None) -> str:
    return _CODES.get(str(code or "").strip().upper(), UNKNOWN)


def label(code: str | None) -> str:
    return LABELS[group(code)]


def is_active(code: str | None) -> bool:
    return group(code) == ACTIVE


def valid_filter(value: str | None) -> str:
    text = str(value or "").strip().lower()
    return text if text in GROUP_ORDER else ""


def counts(accounts: list[dict]) -> dict[str, int]:
    found = {key: 0 for key in GROUP_ORDER}
    for row in accounts:
        found[group(row.get("status"))] += 1
    return found
