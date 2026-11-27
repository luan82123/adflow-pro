"""QL-30: nhập USD, quy đổi sang VND / GBP / EUR theo tỷ giá người dùng tự nhập.

Quy tắc (user đã chốt 27/11/2026):
- Không lấy tỷ giá online. Khách tự nhập «1 USD = x VND / x GBP / x EUR» ở Cài đặt; mỗi lần lưu là một bản mới.
- Làm tròn XUỐNG theo độ chính xác của TikTok (VND 1, USD/GBP/EUR 0,01) để số quy đổi không vượt ý định USD.
- Tỷ giá cũ hơn 7 ngày: cảnh báo. Cũ hơn 30 ngày hoặc chưa có: KHÔNG quy đổi (vẫn nhập theo từng tiền tệ được).
- Quy đổi xảy ra TRƯỚC Guard và được ghi cứng vào mẫu / bản xem trước. Đổi tỷ giá sau đó không tự đổi số tiền.

Không có đường gửi tiền nào trong file này. Kết quả chỉ là số theo tiền tệ tài khoản,
đi tiếp qua đúng Guard / xác nhận / money_gateway như số nhập tay.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import ROUND_DOWN, Decimal, InvalidOperation

TARGETS = ("VND", "GBP", "EUR")
PRECISION = {"VND": Decimal("1"), "USD": Decimal("0.01"), "GBP": Decimal("0.01"), "EUR": Decimal("0.01")}
# Khoảng hợp lý để bắt gõ nhầm (thừa/thiếu số 0). Ngoài khoảng phải bấm xác nhận lần 2.
SANITY = {"VND": (Decimal("10000"), Decimal("50000")), "GBP": (Decimal("0.5"), Decimal("1.5")), "EUR": (Decimal("0.5"), Decimal("1.5"))}
WARN_DAYS = 7
BLOCK_DAYS = 30
MAX_USD = Decimal("100000000")


def parse_decimal(value, *, thousands_dot: bool = False) -> Decimal | None:
    """Chuỗi → Decimal. Rỗng, chữ, NaN, inf, âm → None.

    thousands_dot=False (USD/GBP/EUR, mặc định): dấu chấm là thập phân, giống bulkedit.parse_amount
    cho tiền khác VND và giống hộp nhập phía trình duyệt. «99.999» = 99,999.
    thousands_dot=True (chỉ số VND, ví dụ tỷ giá 25.400): «25.400» = 25400.
    """
    text = str(value if value is not None else "").strip().replace(" ", "").replace("\u00a0", "")
    if not text:
        return None
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif text.count(",") == 1 and (not thousands_dot or len(text.split(",")[1]) != 3):
        text = text.replace(",", ".")
    elif "," in text:
        text = text.replace(",", "")
    elif text.count(".") > 1:
        text = text.replace(".", "")
    elif thousands_dot and text.count(".") == 1:
        head, tail = text.split(".")
        if len(tail) == 3 and head not in ("", "0") and head.isdigit():
            text = head + tail
    try:
        number = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite() or number < 0:
        return None
    return number


def round_for(amount: Decimal, currency: str) -> Decimal:
    step = PRECISION.get(str(currency or "").upper(), Decimal("0.01"))
    return amount.quantize(step, rounding=ROUND_DOWN)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_time(text: str) -> datetime | None:
    try:
        return datetime.strptime(str(text or "")[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def load_rates(store) -> dict | None:
    """Bản tỷ giá mới nhất: {version, rates{cur: Decimal}, actor, created_at} hoặc None."""
    row = store.latest_fx_rates() if hasattr(store, "latest_fx_rates") else None
    if not row:
        return None
    try:
        raw = json.loads(row.get("rates_json") or "{}")
    except (TypeError, ValueError):
        return None
    rates = {}
    for cur in TARGETS:
        try:
            value = Decimal(str(raw.get(cur)))
        except (InvalidOperation, ValueError):
            return None
        if not value.is_finite() or value <= 0:
            return None
        rates[cur] = value
    return {"version": int(row["version"]), "rates": rates, "actor": row.get("actor") or "", "created_at": row.get("created_at") or ""}


def age_days(row: dict | None, now: datetime | None = None) -> float | None:
    if not row:
        return None
    moment = _parse_time(row.get("created_at") or "")
    if not moment:
        return None
    return ((now or _utc_now()) - moment).total_seconds() / 86400.0


def freshness(row: dict | None, now: datetime | None = None) -> str:
    """'missing' | 'block' (>30 ngày) | 'warn' (>7 ngày) | 'ok'."""
    days = age_days(row, now)
    if row is None or days is None:
        return "missing"
    if days > BLOCK_DAYS:
        return "block"
    if days > WARN_DAYS:
        return "warn"
    return "ok"


def freshness_message(row: dict | None, now: datetime | None = None) -> str:
    state = freshness(row, now)
    if state == "missing":
        return "Chưa có tỷ giá. Vào Cài đặt → Tỷ giá quy đổi để nhập, hoặc nhập ngân sách theo từng tiền tệ."
    days = int(age_days(row, now) or 0)
    if state == "block":
        return f"Tỷ giá đã {days} ngày chưa cập nhật (quá {BLOCK_DAYS} ngày). Không quy đổi. Cập nhật tỷ giá ở Cài đặt hoặc nhập theo từng tiền tệ."
    if state == "warn":
        return f"Tỷ giá đã {days} ngày chưa cập nhật. Nên kiểm tra lại ở Cài đặt."
    return ""


def validate_rates(form_values: dict, *, confirmed: bool) -> tuple[dict[str, Decimal], list[str], list[str]]:
    """Trả (rates, errors, out_of_band). Ngoài khoảng chỉ chặn khi chưa xác nhận lần 2."""
    rates: dict[str, Decimal] = {}
    errors: list[str] = []
    odd: list[str] = []
    for cur in TARGETS:
        value = parse_decimal(form_values.get(cur), thousands_dot=(cur == "VND"))
        if value is None or value <= 0:
            errors.append(f"Tỷ giá {cur} phải là số dương.")
            continue
        low, high = SANITY[cur]
        if not (low <= value <= high):
            odd.append(f"1 USD = {value.normalize():f} {cur} nằm ngoài khoảng thường gặp ({low:f}–{high:f}). Kiểm tra lại số 0.")
        rates[cur] = value
    if odd and not confirmed:
        errors.extend(odd)
    return rates, errors, odd


def save_rates(store, form_values: dict, actor: str, *, confirmed: bool = False) -> tuple[dict | None, list[str], list[str]]:
    rates, errors, odd = validate_rates(form_values, confirmed=confirmed)
    if errors:
        return None, errors, odd
    payload = json.dumps({cur: f"{rates[cur].normalize():f}" for cur in TARGETS})
    version = store.add_fx_rates(payload, actor)
    store.audit("fx_rates", "1 USD = " + " / ".join(f"{rates[cur].normalize():f} {cur}" for cur in TARGETS) + f" (v{version})", actor)
    return load_rates(store), [], odd


def convert(usd: Decimal, currency: str, row: dict) -> Decimal:
    """USD → tiền tệ tài khoản, làm tròn xuống. USD giữ nguyên (làm tròn xuống 0,01)."""
    cur = str(currency or "").upper()
    if cur == "USD":
        return round_for(usd, "USD")
    rate = (row or {}).get("rates", {}).get(cur)
    if rate is None:
        raise ValueError(f"Chưa có tỷ giá {cur}.")
    return round_for(usd * rate, cur)


def usable(row: dict | None, now: datetime | None = None) -> tuple[bool, str]:
    state = freshness(row, now)
    if state in ("missing", "block"):
        return False, freshness_message(row, now)
    return True, freshness_message(row, now)


def apply_usd_budget(data: dict, store, usd_text, now: datetime | None = None) -> list[str]:
    """Mẫu «Nhập theo USD»: ghi số đã quy đổi vào data['budgets'] + budget_source. Trả lỗi (rỗng nếu ổn).

    Có lỗi thì KHÔNG đổi data['budgets'].
    """
    usd = parse_decimal(usd_text)
    if usd is None or usd <= 0:
        return ["Ngân sách USD phải là số dương."]
    if usd > MAX_USD:
        return ["Ngân sách USD quá lớn."]
    row = load_rates(store)
    ok, message = usable(row, now)
    if not ok:
        return [message]
    amounts = {"USD": round_for(usd, "USD")}
    if amounts["USD"] <= 0:
        return ["Ngân sách USD phải từ 0,01 trở lên."]
    for cur in TARGETS:
        amounts[cur] = convert(usd, cur, row)
        if amounts[cur] <= 0:
            return [f"{usd:f} USD quy đổi ra 0 {cur}. Nhập số lớn hơn."]
    data["budgets"] = {cur: float(amounts[cur]) for cur in ("VND", "USD", "GBP", "EUR")}
    data["budget_input_mode"] = "usd"
    data["budget_source"] = {
        "usd": f"{amounts['USD']:f}",
        "rate_version": row["version"],
        "rates": {cur: f"{row['rates'][cur].normalize():f}" for cur in TARGETS},
        "rates_at": row["created_at"],
        "converted": {cur: f"{amounts[cur]:f}" for cur in ("VND", "USD", "GBP", "EUR")},
        "rounding": "down",
    }
    return []


def template_rate_drift(data: dict, store) -> str:
    """Mẫu lưu theo USD và tỷ giá đã đổi từ đó: trả câu banner. Không đổi số tiền."""
    source = (data or {}).get("budget_source") or {}
    if not isinstance(source, dict) or not source.get("rate_version"):
        return ""
    row = load_rates(store)
    if not row or int(row["version"]) == int(source.get("rate_version") or 0):
        return ""
    return (
        f"Tỷ giá đã đổi từ khi lưu mẫu (mẫu dùng bản v{source.get('rate_version')}, hiện là v{row['version']}). "
        "Ngân sách trong mẫu GIỮ NGUYÊN. Bấm «Quy đổi lại» rồi lưu nếu muốn dùng tỷ giá mới."
    )
