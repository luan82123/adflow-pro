"""Cổng duy nhất cho mọi ghi TikTok lên tài khoản quảng cáo.

Mọi request tạo, ENABLE, DISABLE, DELETE hoặc sửa ngân sách phải đi qua ``call``.
Client từ chối khi contextvar chưa được ``call`` bật. Hai cửa sổ có tên
``emergency_stop`` (nút Dừng tất cả và Telegram /stopall) và ``halt_disable``
(tắt object của chính lượt đang huỷ) chỉ được gửi DISABLE.
"""

from __future__ import annotations

import contextvars
import os
from dataclasses import dataclass
from dataclasses import field as dc_field

_ACTIVE = contextvars.ContextVar("adflow_money_gateway", default=None)
_INACTIVE = object()

MONEY_PATHS = frozenset({
    "/campaign/create/",
    "/adgroup/create/",
    "/ad/create/",
    "/campaign/gmv_max/create/",
    "/adgroup/rf/create/",
    "/smart_plus/campaign/create/",
    "/smart_plus/adgroup/create/",
    "/smart_plus/ad/create/",
    "/adgroup/budget/update/",
    "/campaign/update/",
})
STATUS_PATHS = frozenset({
    "/campaign/status/update/",
    "/adgroup/status/update/",
    "/ad/status/update/",
    "/smart_plus/campaign/status/update/",
    "/smart_plus/adgroup/status/update/",
    "/smart_plus/ad/status/update/",
})
SPEND_NEUTRAL_STATUSES = frozenset({"DISABLE", "DELETE", "DELETED"})

# Không có route nhân bản chiến dịch, không có route áp preset lên TikTok,
# và không có endpoint sửa bid riêng. Bid nằm trong body tạo nhóm.


class MoneyGatewayRequired(Exception):
    """Client nhận ghi tiền khi không đứng trong call()."""


class MoneyRefused(Exception):
    """Cổng từ chối trước khi có request."""


@dataclass
class Intent:
    store: object = None
    kind: str = "create"
    job: dict | None = None
    item: dict | None = None
    user_confirmed: bool = False
    advertiser_id: str = ""
    level: str = "campaign"
    object_id: str = ""
    field: str = "create"
    currency: str = ""
    stored_rows: list = dc_field(default_factory=list)
    new_amount: float | None = None
    old_amount: float | None = None
    budget_mode: str = ""
    actor: str = "system"
    source: str = "gateway"
    plan_id: str = ""
    allow_cancelled: bool = False
    amounts: list = dc_field(default_factory=list)


def is_money_request(path: str, body: dict | None) -> bool:
    """Mọi status update cũng là ghi tài khoản thật. Ngoại lệ nằm ở context, không ở path."""
    if path in MONEY_PATHS or path in STATUS_PATHS:
        return True
    return False


def assert_gateway(path: str, body: dict | None) -> None:
    if not is_money_request(path, body):
        return
    active = _ACTIVE.get()
    if active in ("halt_disable", "emergency_stop"):
        status = str((body or {}).get("operation_status") or "").upper()
        if path in STATUS_PATHS and status == "DISABLE":
            return
        raise MoneyGatewayRequired("Cửa sổ dừng chỉ được gửi DISABLE.")
    if active in (None, _INACTIVE):
        raise MoneyGatewayRequired("Ghi tiền phải đi qua cổng money_gateway.")


def open_test_seed():
    if not os.environ.get("PYTEST_CURRENT_TEST"):
        raise RuntimeError("seed cổng chỉ mở trong pytest")
    return _ACTIVE.set("seed")


def close_test_seed(token) -> None:
    _ACTIVE.reset(token)


def suspend_seed():
    return _ACTIVE.set(_INACTIVE)


def resume_seed(token) -> None:
    _ACTIVE.reset(token)


def _currencies(reasons: list[str]) -> set[str]:
    codes = ("VND", "USD", "GBP", "EUR")
    return {code for code in codes if any(code in reason for reason in reasons)}


def confirmation_covers(store, job: dict, item: dict, verdict) -> bool:
    status = getattr(verdict, "status", "") or ""
    if status != "warn":
        return True
    if store is None or store.get_setting(f"guard_confirmed:{job['id']}") != "1":
        return False
    import json

    raw = store.get_setting(f"guard_verdict:{job['id']}") or ""
    try:
        saved_rows = json.loads(raw) if raw else []
    except json.JSONDecodeError:
        saved_rows = []
    overrides = (item or {}).get("overrides") or {}
    position = 0
    for index, row in enumerate((job or {}).get("items") or []):
        if row.get("id") == (item or {}).get("id"):
            position = index
            break
    key = (str((item or {}).get("advertiser_id") or ""), overrides.get("_item_index", position))
    saved = next((row for row in saved_rows if (row.get("advertiser_id"), row.get("index")) == key), None)
    if not saved or saved.get("status") != "warn":
        return False
    current = list(getattr(verdict, "reasons", None) or [])
    saved_reasons = list(saved.get("reasons") or [])
    if _currencies(current) and _currencies(saved_reasons) and _currencies(current) != _currencies(saved_reasons):
        return False
    if current == saved_reasons:
        return True
    return bool(current) and all(reason in saved_reasons for reason in current)


def _halted(store, job: dict | None, *, allow_cancelled: bool = False) -> str:
    if store is None:
        return ""
    if store.get_setting("launch_halt") == "1":
        return "Đang dừng khẩn cấp. Không gửi ghi tiền."
    if allow_cancelled:
        return ""
    if job and store.get_setting(f"job_cancel:{job['id']}") == "1":
        return "Lượt đã huỷ. Không gửi ghi tiền."
    if job and job.get("status") == "cancelled":
        return "Lượt đã huỷ. Không gửi ghi tiền."
    return ""


def evaluate(intent: Intent) -> str:
    """Một quyết định cho mọi lần gửi: công tắc, huỷ, trần mới, verdict, xác nhận."""
    from guard import authorize_money_write, check_budget, load_guard, verdicts_for_launch

    if intent.store is not None and __import__("guard").live_bulk_locked(intent.store):
        return authorize_money_write([], confirmed=True, store=intent.store)
    halted = _halted(intent.store, intent.job, allow_cancelled=intent.allow_cancelled)
    if halted:
        return halted
    if intent.kind == "delete":
        if not intent.user_confirmed:
            return "Cần xác nhận trước khi xoá."
        return ""
    if intent.kind == "disable":
        return ""
    if intent.kind == "budget":
        from guard import currency_block

        problem = currency_block(intent.advertiser_id, intent.currency)
        if problem:
            return problem
    if intent.kind == "budget" and intent.new_amount is not None:
        config = load_guard(intent.store)
        if config is None:
            return "Không tải được Budget Guard. Không gửi ngân sách."
        verdict = check_budget(
            config,
            "campaign" if intent.level == "campaign" else "adgroup",
            intent.currency,
            intent.new_amount,
            old=intent.old_amount,
        )
        return _budget_decision(intent, [verdict])
    if intent.kind == "budget" and intent.amounts:
        config = load_guard(intent.store)
        if config is None:
            return "Không tải được Budget Guard. Không gửi ngân sách."
        verdicts = [
            check_budget(config, "campaign" if intent.level == "campaign" else "adgroup", intent.currency, amount, old=old)
            for amount, old in intent.amounts
        ]
        return _budget_decision(intent, verdicts)
    if intent.kind == "create":
        if intent.source == "sandbox_script":
            return authorize_money_write([], confirmed=True, store=intent.store)
        if intent.store is not None and (intent.job is None or intent.item is None):
            return "Không gửi tạo chiến dịch khi không gắn với một lượt."
        if intent.job is None or intent.item is None:
            return authorize_money_write([], confirmed=True, store=intent.store)
        verdicts = verdicts_for_launch(intent.store, intent.job.get("spec") or {}, [intent.item])
        covered = bool(verdicts) and confirmation_covers(intent.store, intent.job, intent.item, verdicts[0])
        return authorize_money_write(verdicts, confirmed=covered or intent.user_confirmed, store=intent.store)
    return authorize_money_write([], confirmed=True, store=intent.store)


def _budget_decision(intent: Intent, verdicts: list) -> str:
    """Warn chỉ được gửi khi second_confirm đúng và lý do hiện tại là tập con của warn đã lưu."""
    from guard import authorize_money_write

    stored = list(intent.stored_rows or [])
    if not stored:
        refusal = authorize_money_write(verdicts, confirmed=intent.user_confirmed, store=intent.store)
        reasons = []
        for verdict in verdicts:
            reasons.extend(list(verdict.reasons))
        if refusal and reasons and len(verdicts) == 1:
            return refusal + " " + " ".join(reasons)
        return refusal
    for index, verdict in enumerate(verdicts):
        row = stored[index] if index < len(stored) else {}
        if verdict.status == "block":
            return "Budget Guard chặn: " + " ".join(verdict.reasons)
        if verdict.status != "warn":
            continue
        current = list(verdict.reasons)
        saved = list((row or {}).get("reasons") or [])
        stored_status = str((row or {}).get("verdict") or "")
        same_currency = not (_currencies(current) and _currencies(saved) and _currencies(current) != _currencies(saved))
        subset = stored_status == "warn" and same_currency and bool(current) and all(reason in saved for reason in current)
        if intent.user_confirmed and subset:
            continue
        if stored_status != "warn" or current != saved or not same_currency:
            return "Có cảnh báo Budget Guard mới. Hãy xem trước lại và xác nhận lần 2."
        refusal = authorize_money_write([verdict], confirmed=False, store=intent.store)
        if refusal and current:
            return refusal + " " + " ".join(current)
        return refusal
    return ""


def preview(store, verdicts, *, confirmed: bool) -> str:
    """Kiểm tra đồng bộ trên request HTTP. Cùng hàm authorize mà lần gửi sẽ gọi lại."""
    from guard import authorize_money_write

    return authorize_money_write(verdicts, confirmed=confirmed, store=store)


def _log(intent: Intent, *, outcome: str, message: str = "", code: str = "", request_id: str = "") -> None:
    store = intent.store
    if store is None:
        return
    try:
        from appconfig import effective_mode

        store.log_change(
            actor=intent.actor,
            source=intent.source,
            mode=effective_mode(),
            advertiser_id=intent.advertiser_id,
            level=intent.level if intent.level in ("campaign", "adgroup", "ad") else "campaign",
            object_id=intent.object_id,
            field=intent.field or intent.kind,
            old_value="" if intent.old_amount is None else intent.old_amount,
            new_value="" if intent.new_amount is None else intent.new_amount,
            currency=intent.currency or "",
            outcome=outcome,
            guard_reasons=message,
            tiktok_code=code,
            tiktok_message=message,
            request_id=request_id,
            plan_id=intent.plan_id,
        )
    except Exception:
        return


def call(api, method_name: str, *args, intent: Intent | None = None):
    intent = intent or Intent()
    refusal = evaluate(intent)
    if refusal:
        _log(intent, outcome="blocked", message=refusal)
        raise MoneyRefused(refusal)
    token = _ACTIVE.set("send")
    try:
        result = getattr(api, method_name)(*args)
    except Exception as exc:
        request_id = str(getattr(exc, "request_id", "") or getattr(api, "last_request_id", "") or "")
        code = "" if getattr(exc, "code", None) is None else str(exc.code)
        outcome = "ambiguous" if getattr(exc, "ambiguous", False) else "error"
        _log(intent, outcome=outcome, message=str(exc), code=code, request_id=request_id)
        raise
    else:
        if intent.source not in {"bulk_edit", "monitor"}:
            _log(intent, outcome="success", request_id=str(getattr(api, "last_request_id", "") or ""))
        return result
    finally:
        _ACTIVE.reset(token)


def _status_method(kind: str, mode: str) -> str:
    if mode == "smart_plus":
        return {"campaign": "smart_plus_campaign_status_update", "adgroup": "smart_plus_adgroup_status_update"}.get(kind, "smart_plus_ad_status_update")
    return {"campaign": "campaign_status_update", "adgroup": "adgroup_status_update"}.get(kind, "ad_status_update")


class _Window:
    def __init__(self, name: str, store, detail: str, actor: str):
        self.name = name
        self.store = store
        self.detail = detail
        self.actor = actor
        self.token = None

    def __enter__(self):
        if self.store is not None:
            self.store.audit(self.name, self.detail, self.actor, "")
        self.token = _ACTIVE.set(self.name)
        return self

    def __exit__(self, *exc):
        _ACTIVE.reset(self.token)
        return False


def halt_disable(store, detail: str):
    """Ngoại lệ có tên: tắt object của chính lượt đang huỷ, kể cả khi công tắc tắt."""
    return _Window("halt_disable", store, detail, "system")


def emergency_stop(store, detail: str, actor: str = "admin"):
    """Ngoại lệ có tên: dừng khẩn cấp do người dùng hoặc Telegram /stopall."""
    return _Window("emergency_stop", store, detail, actor)


def send_status(api, advertiser_id: str, kind: str, object_ids, status: str, mode: str, intent: Intent | None = None):
    """ENABLE, DISABLE và DELETE đều qua call(), trừ khi đang ở ngoại lệ halt/emergency."""
    wanted = str(status or "").upper()
    method = _status_method(kind, mode)
    ids = list(object_ids)
    if wanted == "DISABLE" and _ACTIVE.get() in ("halt_disable", "emergency_stop"):
        return getattr(api, method)(advertiser_id, ids, wanted)
    intent = intent or Intent(advertiser_id=advertiser_id, level=kind, field="operation_status")
    intent.kind = "delete" if wanted == "DELETE" else ("enable" if wanted == "ENABLE" else "disable")
    intent.advertiser_id = intent.advertiser_id or advertiser_id
    intent.level = kind
    intent.field = "operation_status"
    return call(api, method, advertiser_id, ids, wanted, intent=intent)


def evaluate_resume(store, job: dict, *, user_confirmed: bool) -> str:
    from guard import authorize_money_write, verdicts_for_launch

    items = job.get("items") or []
    refusal = evaluate(Intent(store=store, kind="enable", job=job))
    if refusal:
        return refusal
    verdicts = verdicts_for_launch(store, job.get("spec") or {}, items) if items else []
    covered = user_confirmed or (
        len(items) == len(verdicts) and all(confirmation_covers(store, job, item, verdict) for item, verdict in zip(items, verdicts))
    )
    refusal = authorize_money_write(verdicts, confirmed=covered, store=store)
    if refusal:
        return refusal
    if user_confirmed and items:
        import json

        payload = []
        for index, verdict in enumerate(verdicts):
            item = items[index]
            overrides = item.get("overrides") or {}
            payload.append({
                "advertiser_id": str(item.get("advertiser_id") or ""),
                "index": overrides.get("_item_index", index),
                "status": verdict.status,
                "reasons": list(verdict.reasons),
            })
        store.set_setting(f"guard_confirmed:{job['id']}", "1")
        store.set_setting(f"guard_verdict:{job['id']}", json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return ""
