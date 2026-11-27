"""Budget Guard. Thuần logic, không gọi TikTok."""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field

import builder
from moneyfmt import money

DEFAULT_MAX = {"VND": 50_000_000, "USD": 2000, "GBP": 2000, "EUR": 2000}


@dataclass
class GuardConfig:
    max_daily: dict
    zero_factor: float
    minimums: dict


@dataclass
class Verdict:
    status: str
    reasons: list[str] = field(default_factory=list)


def load_guard(store) -> GuardConfig:
    from app import load_minimums

    raw = {}
    if store is not None:
        import json

        text = store.get_setting("budget_guard") or ""
        if text:
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = {}
            if isinstance(parsed, dict):
                raw = parsed
    maximum = {"campaign": dict(DEFAULT_MAX), "adgroup": dict(DEFAULT_MAX)}
    saved = raw.get("max_daily") if isinstance(raw.get("max_daily"), dict) else {}
    for level in ("campaign", "adgroup"):
        source = saved.get(level) if isinstance(saved.get(level), dict) else saved
        if isinstance(source, dict):
            for currency, value in source.items():
                try:
                    number = float(value)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(number) and number > 0:
                    maximum[level][str(currency).upper()] = number
    try:
        factor = float(raw.get("zero_factor", 5))
    except (TypeError, ValueError):
        factor = 5
    if not math.isfinite(factor) or factor <= 0:
        factor = 5
    return GuardConfig(max_daily=maximum, zero_factor=factor, minimums=load_minimums(store) if store is not None else load_minimums(None))


def _finite(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def check_budget(config: GuardConfig, level: str, currency: str, new, old=None, peers=()) -> Verdict:
    """Thứ tự: không hữu hạn hoặc ≤ 0, thiếu cấu hình, dưới min, trên max, rồi mới cảnh báo thừa số."""
    cur = str(currency or "").upper()
    amount = _finite(new)
    if amount is None or amount <= 0:
        return Verdict("block", ["Ngân sách phải là số hữu hạn lớn hơn 0."])
    level_key = "campaign_daily" if level == "campaign" else "adgroup_daily"
    minimum = (config.minimums.get(level_key) or {}).get(cur)
    maximum = (config.max_daily.get("campaign" if level == "campaign" else "adgroup") or {}).get(cur)
    if minimum is None or maximum is None:
        return Verdict("block", [f"Chưa cấu hình Budget Guard cho {cur}."])
    if amount > float(maximum):
        return Verdict("block", [f"Ngân sách {money(amount, cur)} vượt trần {money(float(maximum), cur)}."])
    if amount < float(minimum):
        floor = _api_floor(level, cur)
        if floor is not None and amount < float(floor):
            return Verdict("block", [f"Ngân sách {money(amount, cur)} thấp hơn mức tối thiểu và sàn TikTok {money(float(floor), cur)}."])
        shown = float(minimum)
        return Verdict(
            "warn",
            [f"Ngân sách {money(amount, cur)} thấp hơn mức tối thiểu đã cấu hình {money(shown, cur)}. Cần xác nhận lần 2."],
        )
    reasons: list[str] = []
    previous = _finite(old)
    if previous is not None and previous > 0 and amount >= config.zero_factor * previous:
        reasons.append(f"Ngân sách mới gấp {config.zero_factor:g} lần mức cũ.")
    positive = [number for number in (_finite(item) for item in peers) if number is not None and number > 0]
    middle = statistics.median(positive) if positive else None
    if middle is not None and middle > 0 and amount >= config.zero_factor * middle:
        reasons.append(f"Ngân sách mới gấp {config.zero_factor:g} lần mức trung vị của các tài khoản cùng lượt.")
    if previous is not None and previous > 0:
        _extra_zero(reasons, amount, previous, cur)
    if middle is not None and middle > 0:
        _extra_zero(reasons, amount, middle, cur)
    if not (previous is not None and previous > 0) and not positive and amount >= 20 * float(minimum):
        reasons.append(f"Ngân sách {money(amount, cur)} gấp 20 lần mức tối thiểu đã cấu hình, có thể nhập thừa số 0.")
    if reasons:
        return Verdict("warn", reasons)
    return Verdict("ok", [])


def _extra_zero(reasons: list[str], amount: float, ref: float, currency: str) -> None:
    """~10× hoặc ~100× mức tham chiếu: có thể nhập thừa một hoặc hai số 0."""
    if ref <= 0:
        return
    ratio = amount / ref
    band = 10 if 9.5 <= ratio <= 10.5 else 100 if 95 <= ratio <= 105 else None
    if band is None:
        return
    text = f"Ngân sách {money(amount, currency)} gấp {band} lần mức tham chiếu, có thể nhập thừa số 0."
    if text not in reasons:
        reasons.append(text)


KNOWN_CURRENCIES = {"VND", "USD", "GBP", "EUR"}


def currency_block(advertiser_id, currency) -> str:
    code = str(currency or "").strip().upper()
    if code in KNOWN_CURRENCIES:
        return ""
    name = str(advertiser_id or "").strip() or "này"
    return f"Chưa đọc được tiền tệ của tài khoản {name} từ TikTok. Đồng bộ lại rồi thử."


def check_spec(config: GuardConfig, spec: dict, account: dict, peers=()) -> Verdict:
    """Ngân sách chiến dịch khi bật CBO, ngược lại ngân sách nhóm. Không sửa spec."""
    campaign = spec.get("campaign") or {}
    adgroup = spec.get("adgroup") or {}
    if campaign.get("budget_optimize_on"):
        level = "campaign"
        mode = str(campaign.get("budget_mode") or "")
        amount = campaign.get("budget")
    else:
        level = "adgroup"
        mode = str(adgroup.get("budget_mode") or campaign.get("budget_mode") or "")
        amount = adgroup.get("budget")
    if mode == "BUDGET_MODE_INFINITE":
        return Verdict("ok", [])
    currency = str((account or {}).get("currency") or "").strip().upper()
    problem = currency_block((account or {}).get("advertiser_id") or "", currency)
    if problem:
        return Verdict("block", [problem])
    # TODO: BUDGET_MODE_TOTAL chưa chia theo số ngày; hiện chỉ so min/max một lần.
    verdict = check_budget(config, level, currency, amount, peers=peers)
    if verdict.status == "block" and any("tối thiểu" in item for item in verdict.reasons):
        cur = str(currency).upper()
        floor = _api_floor(level, cur)
        number = _finite(amount)
        if floor is not None and number is not None and number < float(floor):
            return verdict
        if floor is not None and number is not None and number >= float(floor):
            minimum = (config.minimums.get("campaign_daily" if level == "campaign" else "adgroup_daily") or {}).get(cur)
            shown = float(minimum) if minimum is not None else float(floor)
            return Verdict(
                "warn",
                [f"Ngân sách {money(number, cur)} thấp hơn mức tối thiểu đã cấu hình {money(shown, cur)}. Cần xác nhận lần 2."],
            )
    return verdict


def authorize_money_write(verdicts, *, confirmed: bool, store=None) -> str:
    """Một cổng cho mọi đường tạo, bật hoặc đổi ngân sách. Block không có cách bỏ qua. Warn cần xác nhận.

    Công tắc ghi trên tài khoản thật cũng nằm ở đây, nên mọi đường gọi cổng đều kế thừa.
    """
    if live_bulk_locked(store):
        return "Ghi trên tài khoản thật đang tắt. Quản trị viên bật ở Cài đặt → Ghi trên tài khoản thật."
    blocked: list[str] = []
    warned: list[str] = []
    for verdict in verdicts or []:
        status = getattr(verdict, "status", None) or (verdict.get("status") if isinstance(verdict, dict) else "")
        reasons = list(getattr(verdict, "reasons", None) or (verdict.get("reasons") if isinstance(verdict, dict) else []) or [])
        if status == "block":
            blocked.extend(reasons)
        elif status == "warn":
            warned.extend(reasons)
    if blocked:
        return "Budget Guard chặn: " + " ".join(blocked)
    if warned and not confirmed:
        return "Có cảnh báo Budget Guard. Đánh dấu xác nhận lần 2 trước khi chạy."
    return ""


def verdicts_for_launch(store, spec: dict, items: list[dict]) -> list[Verdict]:
    """Đọc lại spec và ngân sách từng dòng của job theo cấu hình Guard hiện tại."""
    import json

    config = load_guard(store)
    accounts = {str(row.get("advertiser_id")): row for row in store.list_accounts()}
    posted: list[float | None] = []
    for item in items:
        raw = str(((item.get("overrides") or {}).get("budget")) or "").strip()
        try:
            posted.append(float(raw) if raw else None)
        except ValueError:
            posted.append(None)
    found: list[Verdict] = []
    for item, amount in zip(items, posted):
        account = accounts.get(str(item.get("advertiser_id"))) or {"advertiser_id": item.get("advertiser_id"), "currency": ""}
        import builder

        resolved, err = builder.spec_for_account(json.loads(json.dumps(spec or {})), account, override_budget=amount if amount is not None else None)
        if err:
            found.append(Verdict("block", [err]))
            continue
        peers = [value for other, value in zip(items, posted) if other is not item and value]
        found.append(check_spec(config, resolved, account, peers=peers))
    return found


def live_write_enabled(store) -> bool:
    """allow_live_bulk_writes != \"0\". Bản bán mặc định bật. Mock và pytest mặc định tắt."""
    import os

    from appconfig import effective_mode

    default = "0" if os.environ.get("PYTEST_CURRENT_TEST") or effective_mode() == "mock" else "1"
    raw = ""
    if store is not None:
        raw = (store.get_setting("allow_live_bulk_writes", "") or "").strip()
        if raw not in ("0", "1"):
            raw = (store.get_setting("allow_live_write", "") or "").strip()
    if raw not in ("0", "1"):
        raw = default
    return raw != "0"


def live_bulk_locked(store) -> bool:
    """Live được ghi hàng loạt trừ khi công tắc ghi trên tài khoản thật đang tắt."""
    from appconfig import effective_mode

    if effective_mode() != "live":
        return False
    return not live_write_enabled(store)


def _api_floor(level: str, currency: str) -> float | None:
    """Sàn TikTok theo cấp. Chiến dịch CBO không dùng sàn của nhóm quảng cáo."""
    campaign = {"VND": 200_000, "USD": 50, "GBP": 50, "EUR": 50}
    adgroup = {"VND": 200_000, "USD": 20, "GBP": 20, "EUR": 20}
    table = campaign if level == "campaign" else adgroup
    if currency in table:
        return float(table[currency])
    fallback = builder.CURRENCY_DAILY_MIN.get(currency)
    return float(fallback) if fallback is not None else None
