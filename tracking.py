"""Tracking đơn affiliate: gọi máy chủ adflow-track và tính lãi/lỗ cho Báo cáo.

Chỉ bật khi có ADFLOW_TRACK_URL. Click và đơn nằm trên máy chủ, app chỉ giữ bản sao
danh sách link để chọn nhanh khi sửa mẫu chiến dịch.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal

import fx
from broker_client import START_TIMEOUT, BrokerError, _post_json
from reports import TRACK_METRICS, VN

ERRORS = {
    "license": "Máy chủ tracking không nhận giấy phép của máy này. Mở trang Gói & bản quyền để kiểm tra.",
    "not_allowed": "Máy này chưa được bật tracking. Thêm mã máy cài đặt (trang Giới thiệu) vào máy chủ tracking.",
    "name": "Nhập tên link.",
    "target_click_id": "Link offer phải có {click_id} ở tham số mà network dùng để trả mã click.",
    "target_url": "Link offer phải là địa chỉ https hợp lệ, dài tối đa 2.000 ký tự.",
    "pixel_code": "Mã pixel chỉ gồm chữ và số, ví dụ CXXXXXXXXXXXXXXXXXXX.",
    "pixel_token": "Access Token chưa đúng. Tạo lại trong Events Manager rồi dán đủ chuỗi.",
}
SKIP_REASONS = {
    "no_click": "Không khớp click nào",
    "no_ttclid": "Click không có ttclid",
    "no_pixel": "Chưa cài pixel",
    "rejected": "Đơn bị huỷ",
}
# TikTok thay các macro này lúc người xem bấm quảng cáo; ttclid được TikTok tự gắn thêm.
MACROS = "c=__CAMPAIGN_ID__&g=__AID__&a=__CID__"
_LINKS_SETTING = "tracking_links"


def call(store, base: str, path: str, **body) -> dict:
    status, payload = _post_json(
        base + path,
        {"license": store.read_license_token(), "installation_id": store.installation_id(), **body},
        START_TIMEOUT,
    )
    if status != 200 or not payload.get("ok"):
        code = str(payload.get("error") or "")
        raise BrokerError(ERRORS.get(code, f"Máy chủ tracking báo lỗi (HTTP {status}). Thử lại sau."), code or "track")
    return payload


def overview(store, base: str) -> dict:
    data = call(store, base, "/v1/overview")
    clicks = {row["slug"]: row["n"] for row in data["clicks"]}
    orders = {row["slug"]: row["n"] for row in data["orders"]}
    for link in data["links"]:
        link["url"] = f"{base}/c/{link['slug']}?{MACROS}"
        link["clicks"] = clicks.get(link["slug"], 0)
        link["orders"] = orders.get(link["slug"], 0)
    for row in data["recent"]:
        row["time"] = datetime.fromtimestamp(row["ts"], VN).strftime("%d/%m/%Y %H:%M")
        row["skip_text"] = SKIP_REASONS.get(row["last_error"], row["last_error"])
    data["postback_url"] = f"{base}/p/{data['workspace']['postback_key']}"
    store.set_setting(_LINKS_SETTING, json.dumps([{"name": x["name"], "url": x["url"]} for x in data["links"] if x["active"]]))
    return data


def cached_links(store) -> list[dict]:
    return json.loads(store.get_setting(_LINKS_SETTING) or "[]")


def _exchange(amount: float, source: str, target: str, fx_row: dict | None) -> float | None:
    """Đổi qua USD theo tỷ giá ở Cài đặt. Thiếu hoặc quá hạn tỷ giá thì None, không đoán."""
    if source == target:
        return amount
    rates = {"USD": Decimal(1), **(fx_row or {}).get("rates", {})} if fx.usable(fx_row)[0] else {}
    if source not in rates or target not in rates:
        return None
    return float(Decimal(str(amount)) / rates[source] * rates[target])


def attach(rows: list[dict], report: dict, fx_row: dict | None) -> None:
    """Ghi các cột tracking vào row["values"]. Chiến dịch không có click tracking thì để None (hiện «—»)."""
    clicks = {row["id"]: row["clicks"] for row in report["clicks"]}
    orders: dict[str, list[dict]] = {}
    for row in report["orders"]:
        orders.setdefault(row["id"], []).append(row)
    for row in rows:
        values = row["values"]
        values.update(dict.fromkeys(TRACK_METRICS))
        if row["object_id"] not in clicks:
            continue
        mine = orders.get(row["object_id"], [])
        values["t_clicks"] = clicks[row["object_id"]]
        values["t_orders"] = sum(item["orders"] for item in mine)
        values["t_approved"] = sum(item["approved"] for item in mine)
        # Một đơn duyệt không rõ tiền làm cả tổng không còn đúng, nên để trống thay vì cộng thiếu.
        parts = [
            None if item["unpriced"] else _exchange(item["payout"], item["currency"], row["currency"], fx_row)
            for item in mine
            if item["approved"]
        ]
        if None in parts:
            continue
        values["t_payout"] = round(float(sum(parts)), 2)
        if values.get("spend") is not None:
            values["t_profit"] = round(values["t_payout"] - values["spend"], 2)
            values["t_roi"] = values["t_profit"] / values["spend"] * 100 if values["spend"] else None


def report(store, base: str, level: str, start: str, end: str) -> dict:
    """Số theo ngày bấm quảng cáo, giờ Việt Nam. TikTok tính ngày theo múi giờ tài khoản nên có thể lệch vài giờ."""
    first = datetime.fromisoformat(start).replace(tzinfo=VN)
    last = datetime.fromisoformat(end).replace(tzinfo=VN) + timedelta(days=1)
    return call(store, base, "/v1/report", level=level, start=int(first.timestamp()), end=int(last.timestamp()))
