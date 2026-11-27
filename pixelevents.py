"""QL-28 phần A: sự kiện tối ưu theo từng pixel, giống Ads Manager.

Nguồn (chỉ đọc):
- /pixel/list/ (lọc pixel_id): sự kiện tiêu chuẩn. optimization_event = null (vd PAGE_VIEW) thì không tối ưu được.
- /pixel/event/stats/: số lần bắn 7 / 30 ngày để suy trạng thái. TikTok không có trường trạng thái cho
  sự kiện tiêu chuẩn; Ads Manager dùng cửa sổ 90 ngày, API chỉ cho 30 ngày → vài sự kiện có thể hiện
  «Đang chờ» trong khi Ads Manager ghi «Không có hoạt động gần đây». UI có giải thích.
- /custom_conversion/list/: chuyển đổi tùy chỉnh, có activity_status chính thức.

Thiếu quyền (scope) cho stats hoặc custom conversion KHÔNG làm hỏng danh sách: trả cảnh báo, trạng thái «Chưa rõ».
Cache 2 giờ (TikTok làm mới sự kiện 2–4 giờ/lần). «Làm mới» bỏ qua cache.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from redact import redact

TTL_SECONDS = 2 * 3600
ACTIVE = "ACTIVE"
QUIET = "NO_RECENT_ACTIVITY"
WAITING = "WAITING_FOR_ACTIVITY"
UNKNOWN = "UNKNOWN"
STATUS_LABELS = {
    ACTIVE: "Đang hoạt động",
    QUIET: "Không có hoạt động gần đây",
    WAITING: "Đang chờ hoạt động",
    UNKNOWN: "Chưa rõ",
}
# TikTok: custom_conversion_id chỉ hợp lệ khi CC ở trạng thái ACTIVE hoặc NO_RECENT_ACTIVITY.
CC_ELIGIBLE = {ACTIVE, QUIET}


def _utc_date(days_ago: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime("%Y-%m-%d")


def _norm(value) -> str:
    return "".join(ch for ch in str(value or "").lower() if ch.isalnum())


def _stats_rows(api, adv: str, pixel_id: str, days: int) -> list[dict]:
    data = api.pixel_event_stats(adv, [pixel_id], _utc_date(days - 1), _utc_date(0)) or {}
    rows = data.get("statistics") or data.get("list") or data.get("stats") or []
    flat: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        # TikTok thật trả lồng theo pixel: {"statistics": [{"statistics": [ {pixel_event_type, total_count…} ]}]}
        inner = row.get("statistics")
        if isinstance(inner, list):
            flat.extend(item for item in inner if isinstance(item, dict))
        else:
            flat.append(row)
    return flat


def _counts(rows: list[dict]) -> dict[str, int]:
    """Số lần bắn theo MỌI khóa chữ trong dòng thống kê (đã chuẩn hoá), vì TikTok có thể đặt tên
    sự kiện ở pixel_event_type, custom_event_type, event_type, event_code hay event_name."""
    found: dict[str, int] = {}
    for row in rows:
        total = None
        for key in ("total_count", "count", "event_count", "total"):
            if row.get(key) not in (None, ""):
                try:
                    total = int(float(row.get(key)))
                except (TypeError, ValueError):
                    total = None
                break
        if total is None:
            continue
        for key, value in row.items():
            if key in ("pixel_id", "total_count", "count", "event_count", "total") or not isinstance(value, str) or not value:
                continue
            norm = _norm(value)
            if norm:
                found[norm] = found.get(norm, 0) + total
    return found


def _event_keys(event: dict) -> set[str]:
    keys = set()
    for key in ("optimization_event", "event_type", "custom_event_type", "event_code", "name", "event_id", "event_name"):
        norm = _norm(event.get(key))
        if norm:
            keys.add(norm)
    return keys


def _lookup(counts: dict[str, int] | None, keys: set[str]) -> int | None:
    if counts is None:
        return None
    return max((counts.get(key, 0) for key in keys), default=0)


def derive_status(week: int | None, month: int | None) -> str:
    if week is None or month is None:
        return UNKNOWN
    if week > 0:
        return ACTIVE
    if month > 0:
        return QUIET
    return WAITING


def _fresh(adv: str, pixel_id: str, api) -> dict:
    from tiktok_api import TikTokError

    warnings: list[str] = []
    listing = api.pixel_list(adv, pixel_id=pixel_id) or {}
    pixel = next((p for p in listing.get("pixels") or [] if str(p.get("pixel_id")) == str(pixel_id)), None)
    if not pixel:
        raise TikTokError("Không thấy pixel này trên tài khoản. Đồng bộ lại tài khoản.")
    week = month = None
    sample: list[dict] = []
    try:
        week_rows = _stats_rows(api, adv, pixel_id, 7)
        month_rows = _stats_rows(api, adv, pixel_id, 30)
        sample = [{k: v for k, v in row.items() if k != "pixel_id"} for row in month_rows[:5]]
        if month_rows:
            week, month = _counts(week_rows), _counts(month_rows)
        elif pixel.get("events"):
            # TikTok không trả dòng nào: không suy «Đang chờ» từ chỗ trống.
            warnings.append("TikTok không trả số liệu bắn sự kiện cho pixel này. Trạng thái hiện «Chưa rõ».")
    except TikTokError as exc:
        warnings.append("Chưa đọc được số lần bắn sự kiện (App TikTok cần quyền đọc Pixel). Trạng thái hiện «Chưa rõ».")
    standard = []
    for event in pixel.get("events") or []:
        code = str(event.get("optimization_event") or "")
        etype = str(event.get("event_type") or event.get("custom_event_type") or code)
        keys = _event_keys(event)
        status = derive_status(_lookup(week, keys), _lookup(month, keys))
        standard.append(
            {
                "code": code,
                "event_type": etype,
                "name": event.get("name") or etype,
                "optimizable": bool(code),
                "deprecated": bool(event.get("deprecated")),
                "status": status,
            }
        )
    custom = []
    try:
        data = api.custom_conversion_list(adv, pixel_id) or {}
        for row in data.get("custom_conversions") or data.get("list") or []:
            info = row.get("activity_info") or {}
            status = str(info.get("activity_status") or UNKNOWN)
            custom.append(
                {
                    "custom_conversion_id": str(row.get("custom_conversion_id") or ""),
                    "name": row.get("name") or "",
                    "optimization_event": str(row.get("optimization_event") or ""),
                    "status": status if status in STATUS_LABELS else UNKNOWN,
                    "last_record_time": info.get("last_record_time") or "",
                }
            )
    except TikTokError as exc:
        cc_warning = "Chưa đọc được chuyển đổi tùy chỉnh: App TikTok cần được cấp quyền Custom Conversion."
        cc_detail = redact(str(exc)) or ""
    else:
        cc_warning = cc_detail = ""
    return {"pixel_id": str(pixel_id), "pixel_name": pixel.get("pixel_name") or pixel.get("name") or "", "standard": standard, "custom": custom, "warnings": warnings,
            "stats_sample": sample, "cc_warning": cc_warning, "cc_detail": cc_detail}


def load(store, api, adv: str, pixel_id: str, *, refresh: bool = False) -> dict:
    if not refresh:
        hit = store.get_pixel_events(adv, pixel_id)
        if hit:
            try:
                fetched = datetime.strptime(hit["fetched_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            except (TypeError, ValueError):
                fetched = datetime(1970, 1, 1, tzinfo=timezone.utc)
            if (datetime.now(timezone.utc) - fetched).total_seconds() < TTL_SECONDS:
                payload = hit["payload"]
                payload["cached"] = True
                payload["fetched_at"] = hit["fetched_at"]
                return payload
    payload = _fresh(adv, pixel_id, api)
    clean = not payload["warnings"] and not payload.get("cc_warning")
    payload["fetched_at"] = store.put_pixel_events(adv, pixel_id, {k: v for k, v in payload.items() if k not in ("cached", "stats_sample")}) if clean else datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    payload["cached"] = False
    return payload


# Tên hiển thị như Ads Manager (tiếng Việt). Mã không có ở đây dùng tên TikTok trả về.
AM_LABELS = {
    "ON_WEB_DETAIL": "Xem nội dung",
    "SHOPPING": "Mua hàng",
    "COMPLETE_PAYMENT": "Mua hàng",
    "INITIATE_ORDER": "Bắt đầu thanh toán",
    "ON_WEB_REGISTER": "Đăng ký",
    "ON_WEB_CART": "Thêm vào giỏ hàng",
    "ADD_TO_CART": "Thêm vào giỏ hàng",
    "ON_WEB_ORDER": "Đặt hàng",
    "ADD_BILLING": "Thêm thông tin thanh toán",
    "ON_WEB_ADD_BILLING": "Thêm thông tin thanh toán",
    "ON_WEB_SUBSCRIBE": "Đăng ký nhận tin",
    "ON_WEB_SEARCH": "Tìm kiếm",
    "ON_WEB_ADD_TO_WISHLIST": "Thêm vào danh sách yêu thích",
    "FORM": "Gửi biểu mẫu",
    "BUTTON": "Nhấp vào nút",
    "CONSULT": "Liên hệ",
    "DOWNLOAD_START": "Tải xuống",
}
_STATUS_ORDER = {"ACTIVE": 0, "NO_RECENT_ACTIVITY": 1, "UNKNOWN": 2, "WAITING_FOR_ACTIVITY": 3}


def annotate(payload: dict, objective: str, goal: str) -> dict:
    """Thêm allowed + lý do mờ cho từng dòng theo mục tiêu/mục đích tối ưu của mẫu."""
    from builder import EVENT_LABELS, allowed_optimization_events

    allowed = allowed_optimization_events(objective, goal)
    out = dict(payload)
    std = []
    seen_codes: set[str] = set()
    for item in payload.get("standard") or []:
        # Như Ads Manager: tab tiêu chuẩn chỉ có sự kiện tối ưu được (bỏ sự kiện tự tạo / PAGE_VIEW…).
        if not item.get("optimizable") or item.get("code") in seen_codes:
            continue
        seen_codes.add(item["code"])
        row = dict(item)
        row["label"] = AM_LABELS.get(row["code"]) or EVENT_LABELS.get(row["code"], row["name"])
        row["status_label"] = STATUS_LABELS.get(row["status"], STATUS_LABELS[UNKNOWN])
        reason = ""
        if not row["optimizable"]:
            reason = "TikTok không cho tối ưu theo sự kiện này."
        elif row["deprecated"]:
            reason = "Sự kiện đã ngừng dùng."
        elif allowed and row["code"] not in allowed:
            reason = "Không dùng được với mục tiêu này."
        row["allowed"] = not reason
        row["reason"] = reason
        if not row["allowed"]:
            continue  # Như Ads Manager: không liệt kê sự kiện không dùng được cho mục tiêu này.
        std.append(row)
    cc = []
    for item in payload.get("custom") or []:
        row = dict(item)
        row["status_label"] = STATUS_LABELS.get(row["status"], STATUS_LABELS[UNKNOWN])
        reason = ""
        if goal != "CONVERT":
            reason = "Chuyển đổi tùy chỉnh chỉ dùng với mục đích tối ưu Chuyển đổi."
        elif row["status"] not in CC_ELIGIBLE:
            reason = "TikTok chỉ nhận chuyển đổi tùy chỉnh đang hoạt động hoặc không có hoạt động gần đây."
        elif allowed and row["optimization_event"] not in allowed:
            reason = "Sự kiện gốc không dùng được với mục tiêu này."
        row["allowed"] = not reason
        row["reason"] = reason
        cc.append(row)
    # Như Ads Manager: sự kiện tiêu chuẩn dùng được cho mục tiêu mà pixel chưa từng bắn vẫn hiện (chữ xám, «Đang chờ»).
    for code in sorted(allowed or ()):
        if code in seen_codes or code in {"COMPLETE_PAYMENT", "ADD_TO_CART"} and ({"SHOPPING", "ON_WEB_CART"} & seen_codes):
            continue
        label = AM_LABELS.get(code) or EVENT_LABELS.get(code, code)
        if any(row["label"] == label for row in std):
            continue
        std.append({"code": code, "event_type": code, "name": label, "label": label, "optimizable": True, "deprecated": False,
                    "status": WAITING, "status_label": STATUS_LABELS[WAITING], "allowed": True, "reason": "", "not_on_pixel": True})
    std.sort(key=lambda r: (not r["allowed"], _STATUS_ORDER.get(r["status"], 9), r["label"]))
    cc.sort(key=lambda r: (not r["allowed"], _STATUS_ORDER.get(r["status"], 9), r["name"]))
    out["standard"] = std
    out["custom"] = cc
    return out


def check_custom_conversion(api, adv: str, pixel_id: str, cc_id: str, event: str) -> str:
    """Kiểm lại lúc gửi (đọc mới, không dùng cache). Trả câu lỗi hoặc ''."""
    from tiktok_api import TikTokError

    try:
        data = api.custom_conversion_list(adv, pixel_id) or {}
    except TikTokError as exc:
        return "Không kiểm tra được chuyển đổi tùy chỉnh trước khi gửi: " + (redact(str(exc)) or "lỗi TikTok") + ". Không tạo."
    for row in data.get("custom_conversions") or data.get("list") or []:
        if str(row.get("custom_conversion_id")) != str(cc_id):
            continue
        status = str((row.get("activity_info") or {}).get("activity_status") or "")
        if status not in CC_ELIGIBLE:
            return f"Chuyển đổi tùy chỉnh đang ở trạng thái {STATUS_LABELS.get(status, status)}. TikTok sẽ từ chối. Không tạo."
        if str(row.get("optimization_event") or "") != str(event or ""):
            return "Sự kiện tối ưu không khớp sự kiện gốc của chuyển đổi tùy chỉnh. Không tạo."
        return ""
    return "Chuyển đổi tùy chỉnh không còn thuộc pixel đã chọn. Không tạo."
