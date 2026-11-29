"""Bật/tắt và sửa ngân sách hàng loạt. Mọi ghi đi qua writeplan + Budget Guard."""

from __future__ import annotations

import json
import math
import time
from datetime import datetime, timedelta, timezone

from appconfig import effective_mode
from bulk import is_smart_plus_campaign
from guard import load_guard
from redact import redact
from storage import _now
from tiktok_api import DAILY_BUDGET_MODES, TikTokError, TikTokPartial, confirmed_ids
from writeplan import execute as run_plan
from writeplan import prepare

VN = timezone(timedelta(hours=7))
MAX_ITEMS = 200
BATCH = 20


def pause_between_batches() -> None:
    time.sleep(0.5)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def vn_text(value: str, *, clock: bool = False, local: bool = False) -> str:
    """Đổi mốc giờ đã lưu sang giờ Việt Nam để hiển thị.

    local=False: chuỗi là giờ UTC (_utc_now). local=True: chuỗi là giờ của máy (storage._now, ví dụ
    write_plans.expires_at, change_log.created_at). Trước đây coi mọi chuỗi là UTC nên trên máy Windows
    đặt giờ Việt Nam, «Xong lúc» và «hết hạn lúc» bị cộng thêm 7 tiếng.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        naive = datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return text
    moment = naive.astimezone() if local else naive.replace(tzinfo=timezone.utc)
    return moment.astimezone(VN).strftime("%H:%M" if clock else "%H:%M %d/%m/%Y")


def write_block(store, advertiser_ids: list[str] | None = None) -> str:
    from guard import live_bulk_locked

    if live_bulk_locked(store):
        return "Ghi trên tài khoản thật đang tắt. Quản trị viên bật ở Cài đặt → Ghi trên tài khoản thật."
    if store.get_setting("launch_halt") == "1":
        return "Đang dừng khẩn cấp. Không ghi thay đổi."
    inflight = store.inflight_advertisers()
    if advertiser_ids is None and inflight:
        return "Có tài khoản đang tạo chiến dịch. Chờ xong rồi hãy sửa."
    if advertiser_ids and inflight.intersection(str(item) for item in advertiser_ids):
        return "Có tài khoản đang tạo chiến dịch. Chờ xong rồi hãy sửa."
    return ""


def _round_money(amount: float, currency: str) -> float:
    if str(currency or "").upper() == "VND":
        return float(round(amount))
    return float(round(amount, 2))


def parse_amount(text, currency: str) -> float | None:
    raw = str(text or "").strip().replace(" ", "").replace("\u00a0", "")
    if not raw:
        return None
    if str(currency or "").upper() == "VND":
        if raw.count(".") > 1:
            raw = raw.replace(".", "")
        elif raw.count(".") == 1 and raw.split(".")[-1] == "0":
            raw = raw.split(".")[0]
        elif raw.count(".") == 1 and len(raw.split(".")[-1]) == 3:
            raw = raw.replace(".", "")
        raw = raw.replace(",", "")
    else:
        if raw.count(".") > 1 and "," not in raw:
            raw = raw.replace(".", "")
        elif raw.count(",") == 1 and "." not in raw:
            raw = raw.replace(",", ".")
        elif "." in raw and "," in raw:
            if raw.rfind(",") > raw.rfind("."):
                raw = raw.replace(".", "").replace(",", ".")
            else:
                raw = raw.replace(",", "")
    try:
        number = float(raw)
    except ValueError:
        return None
    if not math.isfinite(number):
        return None
    return _round_money(number, currency)


def _effect(mode: str) -> str:
    if mode in DAILY_BUDGET_MODES:
        return "Có hiệu lực khoảng 00:00 ngày hôm sau theo múi giờ tài khoản."
    if mode == "BUDGET_MODE_INFINITE":
        return ""
    return "Có hiệu lực ngay."


def _account_map(store) -> dict[str, dict]:
    return {str(row["advertiser_id"]): row for row in store.list_accounts()}


def _timezone_of(account: dict) -> str:
    raw = account.get("raw_json") or ""
    if isinstance(raw, dict):
        return str(raw.get("timezone") or "")
    try:
        parsed = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        parsed = {}
    return str(parsed.get("timezone") or account.get("timezone") or "")


def _in_lock_window(account: dict) -> bool:
    name = _timezone_of(account)
    if not name:
        return False
    try:
        from zoneinfo import ZoneInfo

        moment = datetime.now(ZoneInfo(name))
    except Exception:
        return False
    return moment.hour == 23 and moment.minute >= 55


def _raw(row: dict) -> dict:
    try:
        parsed = json.loads(row.get("raw_json") or "{}")
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _sync(store, api, advertiser_id: str, level: str) -> str:
    try:
        slim = getattr(api, "list_slim", None)
        if level == "adgroup":
            data = slim("adgroup", advertiser_id) if callable(slim) else api.adgroup_get(advertiser_id)
            id_key, name_key = "adgroup_id", "adgroup_name"
        else:
            data = slim("campaign", advertiser_id) if callable(slim) else api.campaign_get(advertiser_id)
            id_key, name_key = "campaign_id", "campaign_name"
        rows = []
        for raw in data.get("list") or []:
            if not isinstance(raw, dict):
                continue
            object_id = str(raw.get(id_key) or "")
            if not object_id:
                continue
            budget = raw.get("budget")
            rows.append(
                {
                    "object_id": object_id,
                    "name": raw.get(name_key) or raw.get("name") or object_id,
                    "status": raw.get("operation_status") or "ENABLE",
                    "budget": "" if budget is None else budget,
                    "budget_mode": raw.get("budget_mode") or "",
                    "raw_json": json.dumps(raw, ensure_ascii=False),
                }
            )
        synced_at = _utc_now()
        store.replace_campaign_cache(advertiser_id, level, rows, synced_at)
        _mark_sync(store, advertiser_id, level, synced_at=synced_at)
        return ""
    except Exception as exc:
        message = redact(str(exc)) or "Không đọc được danh sách từ TikTok."
        _mark_sync(store, advertiser_id, level, error=message)
        return message


def _mark_sync(store, advertiser_id: str, level: str, *, synced_at: str = "", error: str = "") -> None:
    mark = getattr(store, "mark_account_sync", None)
    if callable(mark):
        try:
            mark(advertiser_id, level, synced_at=synced_at, error=error)
        except Exception:
            pass


def _guard_limits(store) -> dict:
    config = load_guard(store)
    limits = {}
    currencies = set()
    for level in ("campaign", "adgroup"):
        currencies.update((config.max_daily.get(level) or {}).keys())
        currencies.update((config.minimums.get(level + "_daily") or {}).keys())
    for currency in currencies:
        limits[currency] = {}
        for level, min_key in (("campaign", "campaign_daily"), ("adgroup", "adgroup_daily")):
            limits[currency][level] = {
                "min": (config.minimums.get(min_key) or {}).get(currency),
                "max": (config.max_daily.get(level) or {}).get(currency),
            }
    return limits


ROW_CAP = 1000


def _fx_dialog(store) -> dict:
    import fx

    row = fx.load_rates(store)
    ok, note = fx.usable(row)
    return {
        "fx_rates_js": {cur: str(row["rates"][cur]) for cur in fx.TARGETS} if row and ok else {},
        "fx_note": note,
    }


def _recent_error(meta: dict, minutes: int = 30) -> bool:
    at = str((meta or {}).get("error_at") or "")
    if not at or not (meta or {}).get("error"):
        return False
    try:
        when = datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        return False
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - when).total_seconds() < minutes * 60


def campaigns_context(store, api, args: dict, start_background=None) -> dict:
    """start_background(accounts) -> job_id: đọc TK chưa có dữ liệu ở luồng nền thay vì chặn trang.

    Lỗi thật 28/11: mở trang Chiến dịch đọc TikTok lần lượt từng TK chưa có cache, ngay trong request;
    TK Die/Hạn chế đọc lỗi nên không bao giờ có synced_at → lần mở nào cũng đọc lại, trang đứng rất lâu.
    """
    import accstatus
    import readjob

    level = args.get("level") if args.get("level") in ("campaign", "adgroup") else "campaign"
    filters = {
        "advertiser_id": (args.get("advertiser_id") or "").strip(),
        "bc_id": (args.get("bc_id") or "").strip(),
        "status": (args.get("status") or "").strip(),
        "q": (args.get("q") or "").strip(),
        "acc_status": accstatus.valid_filter(args.get("acc_status")),
    }
    accounts = list(_account_map(store).values())
    chosen = accounts
    if filters["advertiser_id"]:
        chosen = [row for row in chosen if str(row["advertiser_id"]) == filters["advertiser_id"]]
    if filters["bc_id"]:
        chosen = [
            row
            for row in chosen
            if filters["bc_id"] in (row.get("bc_ids") or []) or str(row.get("bc_id") or "") == filters["bc_id"]
        ]
    if filters["acc_status"]:
        chosen = [row for row in chosen if accstatus.group(row.get("status")) == filters["acc_status"]]
    refresh = args.get("refresh") == "1"
    include_inactive = args.get("include_inactive") == "1" or bool(filters["advertiser_id"])
    errors: list[str] = []
    failed_accounts: list[dict] = []
    skipped_accounts: list[dict] = []
    # Số trên tab kia lấy từ campaign_cache. Chỉ đồng bộ level đang mở thì tab
    # «Nhóm quảng cáo» đứng ở 0 sau Tạo thật, dù adgroup/get đã có nhóm.
    if refresh and api is not None:
        # QL-31: đọc song song qua bộ giới hạn chung, bỏ qua TK Die/Chờ duyệt (trừ khi lọc đúng 1 TK).
        targets, skipped_accounts = readjob.plan_accounts(chosen, include_inactive=include_inactive)
        result = readjob.run(store, api, targets)
        for adv, value in result.items():
            if value.get("state") in ("error", "timeout"):
                failed_accounts.append({"advertiser_id": adv, "name": value.get("name"), "error": value.get("error")})
                errors.append(value.get("error") or "")
    auto_job = ""
    if api is not None and start_background is not None and not refresh:
        known = {
            name: (store.account_sync_meta(name) if hasattr(store, "account_sync_meta") else {})
            for name in ("campaign", "adgroup")
        }
        targets, _skip = readjob.plan_accounts(chosen, include_inactive=include_inactive)
        present = store.campaign_cache_presence() if hasattr(store, "campaign_cache_presence") else None
        missing = []
        for account in targets:
            advertiser_id = str(account["advertiser_id"])
            for level_name in ("campaign", "adgroup"):
                meta = known[level_name].get(advertiser_id) or {}
                has_cache = (advertiser_id, level_name) in present if present is not None else bool(store.list_campaign_cache(level_name, advertiser_id))
                if meta.get("synced_at") or _recent_error(meta) or has_cache:
                    continue
                missing.append(account)
                break
        if missing:
            auto_job = start_background(missing) or ""
    elif api is not None:
        known = {
            name: (store.account_sync_meta(name) if hasattr(store, "account_sync_meta") else {})
            for name in ("campaign", "adgroup")
        }
        for account in chosen:
            advertiser_id = str(account["advertiser_id"])
            for level_name in ("campaign", "adgroup"):
                if store.list_campaign_cache(level_name, advertiser_id):
                    continue
                # Đã đọc thành công và TK thật sự không có đối tượng: không đọc lại mỗi lần mở trang.
                if (known[level_name].get(advertiser_id) or {}).get("synced_at"):
                    continue
                if any(item["advertiser_id"] == advertiser_id for item in failed_accounts) and refresh:
                    continue
                message = _sync(store, api, advertiser_id, level_name)
                if message and level_name == level:
                    errors.append(message)
                    failed_accounts.append({"advertiser_id": advertiser_id, "name": account.get("name") or advertiser_id, "error": message})
    rows = []
    # Một truy vấn cho mọi TK thay vì mỗi TK một truy vấn (400 TK = 400 lần chờ khoá CSDL).
    by_adv = (
        store.campaign_cache_by_advertiser(level, [str(row["advertiser_id"]) for row in chosen])
        if hasattr(store, "campaign_cache_by_advertiser")
        else None
    )
    for account in chosen:
        advertiser_id = str(account["advertiser_id"])
        cached_rows = by_adv.get(advertiser_id, []) if by_adv is not None else store.list_campaign_cache(level, advertiser_id)
        for cached in cached_rows:
            raw = _raw(cached)
            smart = is_smart_plus_campaign(raw)
            mode = cached.get("budget_mode") or ""
            cbo = bool(raw.get("budget_optimize_on"))
            editable = mode != "BUDGET_MODE_INFINITE" and not smart
            lock = ""
            if level == "campaign" and not cbo:
                editable = False
                lock = "Ngân sách ở cấp nhóm quảng cáo"
            elif smart:
                editable = False
                lock = "Chưa hỗ trợ sửa ngân sách Smart+."
            elif mode == "BUDGET_MODE_INFINITE":
                editable = False
                lock = "Ngân sách không giới hạn."
            status = cached.get("status") or "ENABLE"
            if filters["status"] and status != filters["status"]:
                continue
            query = filters["q"].casefold()
            blob = f"{cached.get('name') or ''} {cached.get('object_id') or ''}".casefold()
            if query and query not in blob:
                continue
            budget = cached.get("budget")
            try:
                budget_value = float(budget) if budget not in (None, "") else None
            except (TypeError, ValueError):
                budget_value = None
            rows.append(
                {
                    "advertiser_id": advertiser_id,
                    "advertiser_name": account.get("name") or advertiser_id,
                    "currency": account.get("currency") or "",
                    "account_status": account.get("status") or "STATUS_ENABLE",
                    "object_id": cached.get("object_id"),
                    "name": cached.get("name") or cached.get("object_id"),
                    "status": status,
                    "budget": budget_value,
                    "budget_mode": mode,
                    "budget_editable": editable,
                    "budget_lock_reason": lock,
                    "smart_plus": smart,
                    "campaign_id": raw.get("campaign_id") or "",
                    "campaign_name": raw.get("campaign_name") or "",
                }
            )
    synced = ""
    if hasattr(store, "campaign_cache_last_synced"):
        last = store.campaign_cache_last_synced(level)
        if last:
            synced = vn_text(last)
    else:
        cached_any = store.list_campaign_cache(level)
        if cached_any:
            synced = vn_text(max(str(row.get("synced_at") or "") for row in cached_any))
    load_error = ""
    cache_error = ""
    errors = [item for item in errors if item]
    if errors and rows:
        cache_error = errors[0]
    elif errors and not rows:
        load_error = errors[0]
    total_rows = len(rows)
    try:
        page = max(1, int(args.get("page") or 1))
    except (TypeError, ValueError):
        page = 1
    pages = max(1, (total_rows + ROW_CAP - 1) // ROW_CAP)
    page = min(page, pages)
    rows = rows[(page - 1) * ROW_CAP : page * ROW_CAP]
    sync_meta = store.account_sync_meta(level) if hasattr(store, "account_sync_meta") else {}
    status_meta = store.account_status_meta() if hasattr(store, "account_status_meta") else {}
    stale_accounts = []
    seen_failed = set()
    for item in failed_accounts:
        if item["advertiser_id"] in seen_failed:
            continue
        seen_failed.add(item["advertiser_id"])
        meta = sync_meta.get(item["advertiser_id"]) or {}
        stale_accounts.append({**item, "synced_at": vn_text(meta.get("synced_at") or "")})
    checked = [str(meta.get("checked_at") or "") for meta in status_meta.values() if meta.get("checked_at")]
    status_errors = [meta for meta in status_meta.values() if meta.get("error")]
    return {
        "level": level,
        "rows": rows,
        "auto_job": auto_job,
        "row_total": total_rows,
        "page": page,
        "pages": pages,
        "row_cap": ROW_CAP,
        "accounts": [
            {
                "advertiser_id": row["advertiser_id"],
                "name": row.get("name") or "",
                "currency": row.get("currency") or "",
                "status": row.get("status") or "",
                "status_group": accstatus.group(row.get("status")),
                "status_label": accstatus.label(row.get("status")),
                "synced_at": vn_text((sync_meta.get(str(row["advertiser_id"])) or {}).get("synced_at") or ""),
                "sync_error": (sync_meta.get(str(row["advertiser_id"])) or {}).get("error") or "",
            }
            for row in accounts
        ],
        "acc_status_counts": accstatus.counts(accounts),
        "acc_status_labels": accstatus.LABELS,
        "acc_status_order": accstatus.GROUP_ORDER,
        "status_checked_at": vn_text(max(checked)) if checked else "",
        "status_stale": bool(status_errors),
        "stale_accounts": stale_accounts,
        "skipped_accounts": [
            {"advertiser_id": str(row["advertiser_id"]), "name": row.get("name") or str(row["advertiser_id"]), "status_label": accstatus.label(row.get("status"))}
            for row in skipped_accounts
        ],
        "include_inactive": include_inactive,
        "read_job": readjob.summary(store.running_read_job()) if hasattr(store, "running_read_job") else {},
        **_fx_dialog(store),
        "filters": filters,
        "counts": store.count_campaign_cache(),
        "cache": {"synced_at": synced, "error": cache_error},
        "load_error": load_error,
        "loading": False,
        "write_block": write_block(store),
        "max_items": MAX_ITEMS,
        "guard_limits": _guard_limits(store),
    }


def _parse_items(values: list[str]) -> list[tuple[str, str]]:
    found = []
    for value in values:
        text = str(value or "")
        if ":" not in text:
            continue
        advertiser_id, object_id = text.split(":", 1)
        if advertiser_id and object_id:
            found.append((advertiser_id, object_id))
    return found


def _lookup(store, api, level: str, pairs: list[tuple[str, str]]) -> list[dict]:
    accounts = _account_map(store)
    found = []
    seen = set()
    for advertiser_id, object_id in pairs:
        key = (advertiser_id, object_id)
        if key in seen:
            continue
        seen.add(key)
        rows = store.list_campaign_cache(level, advertiser_id)
        match = next((row for row in rows if str(row.get("object_id")) == object_id), None)
        if match is None and api is not None:
            _sync(store, api, advertiser_id, level)
            rows = store.list_campaign_cache(level, advertiser_id)
            match = next((row for row in rows if str(row.get("object_id")) == object_id), None)
        if match is None:
            continue
        account = accounts.get(str(advertiser_id)) or {"advertiser_id": advertiser_id, "currency": "", "status": "STATUS_ENABLE"}
        raw = _raw(match)
        try:
            budget = float(match.get("budget")) if match.get("budget") not in (None, "") else 0.0
        except (TypeError, ValueError):
            budget = 0.0
        found.append(
            {
                "advertiser_id": str(advertiser_id),
                "advertiser_name": account.get("name") or advertiser_id,
                "currency": account.get("currency") or "",
                "account_status": account.get("status") or "STATUS_ENABLE",
                "object_id": object_id,
                "object_name": match.get("name") or object_id,
                "level": level,
                "status": match.get("status") or "ENABLE",
                "budget": budget,
                "budget_mode": match.get("budget_mode") or "",
                "smart_plus": is_smart_plus_campaign(raw),
                "cbo": bool(raw.get("budget_optimize_on")),
                "account": account,
            }
        )
    return found


def _view_rows(rows: list[dict]) -> list[dict]:
    view = []
    for row in rows:
        item = dict(row)
        item["verdict"] = {"status": row.get("verdict") or "ok", "reasons": list(row.get("reasons") or [])}
        view.append(item)
    return view


def _plan_context(store, prepared: dict, action: str, level: str, op_label: str) -> dict:
    saved = store.get_plan(prepared["plan_id"]) or {}
    rows = prepared["rows"]
    grouped: dict[str, float] = {}
    for row in rows:
        if row.get("verdict") == "warn" and row.get("field") == "budget":
            cur = str(row.get("currency") or "")
            grouped[cur] = max(grouped.get(cur, 0.0), float(row["new"]))
    confirm_by_currency = [{"currency": cur, "amount": amount} for cur, amount in grouped.items()]
    confirm = confirm_by_currency[0]["amount"] if len(confirm_by_currency) == 1 else ""
    return {
        "plan_id": prepared["plan_id"],
        "digest": prepared["digest"],
        "action": action,
        "level": level,
        "op_label": op_label,
        "expires_at": vn_text(saved.get("expires_at") or "", clock=True, local=True),
        "needs_second_confirm": prepared["needs_second_confirm"],
        "warn_count": prepared["warn_count"],
        "blocked_count": prepared["blocked_count"],
        "confirm_value": confirm,
        "confirm_by_currency": confirm_by_currency,
        "rows": _view_rows(rows),
    }


def build_preview(store, api, form, actor: str) -> tuple[dict, int]:
    level = form.get("level") if form.get("level") in ("campaign", "adgroup") else "campaign"
    action = (form.get("action") or "").strip()
    op = (form.get("budget_op") or "").strip()
    pairs = _parse_items(form.getlist("items") if hasattr(form, "getlist") else form.get("items") or [])
    block = write_block(store, [advertiser for advertiser, _ in pairs])
    if action not in ("enable", "disable", "budget"):
        return {"plan_error": "Thao tác không hợp lệ.", "write_block": block, "plan": {}}, 400
    if len(pairs) > MAX_ITEMS:
        return {"plan_error": "Chỉ chọn tối đa 200 dòng mỗi lần.", "write_block": block, "plan": {}}, 400
    if not pairs:
        return {"plan_error": "Chưa chọn dòng nào.", "write_block": block, "plan": {}}, 400
    selected = _lookup(store, api, level, pairs)
    fx_row = None
    fx_warning = ""
    usd_amount = None
    if action == "budget" and op == "set_usd":
        # QL-30: quy đổi TRƯỚC Guard. Số quy đổi được đóng băng trong bản xem trước;
        # đổi tỷ giá sau đó không đổi số sẽ gửi (execute đọc đúng item["new"] đã ký digest).
        import fx

        fx_row = fx.load_rates(store)
        ok, message = fx.usable(fx_row)
        if not ok:
            return {"plan_error": message, "write_block": block, "plan": {}}, 400
        usd_amount = fx.parse_decimal(form.get("budget_value"))
        if usd_amount is None or usd_amount <= 0 or usd_amount > fx.MAX_USD:
            return {"plan_error": "Số USD không hợp lệ.", "write_block": block, "plan": {}}, 400
        fx_warning = message
    if action == "budget" and op == "set":
        currencies = {row["currency"] for row in selected}
        if len(currencies) > 1:
            return {
                "plan_error": "Không đặt một số cố định khi các tài khoản khác tiền tệ. Hãy dùng phần trăm hoặc lọc một tài khoản.",
                "write_block": block,
                "plan": {},
            }, 400
    items = []
    notes = []
    pct = None
    if action == "budget" and op in ("inc_pct", "dec_pct"):
        try:
            pct = float(str(form.get("budget_value") or "").replace(",", "."))
        except ValueError:
            return {"plan_error": "Phần trăm không hợp lệ.", "write_block": block, "plan": {}}, 400
        if not math.isfinite(pct):
            return {"plan_error": "Phần trăm không hợp lệ.", "write_block": block, "plan": {}}, 400
        if op == "inc_pct" and pct > 1000:
            pct = 1000
            notes.append("Đã kẹp mức tăng về +1000%.")
        if op == "dec_pct" and pct > 99:
            pct = 99
            notes.append("Đã kẹp mức giảm về −99%.")
        if pct < 0:
            pct = 0
    if action == "budget" and op == "set_usd" and fx_warning:
        notes.append(fx_warning)
    op_label = {"enable": "Bật", "disable": "Tắt"}.get(action, "")
    if action == "budget" and op == "set":
        op_label = "Đặt số cố định"
    elif action == "budget" and op == "set_usd":
        op_label = f"Đặt theo USD: {usd_amount:f} USD"
    elif op == "inc_pct":
        op_label = f"Tăng {pct:g}%"
    elif op == "dec_pct":
        op_label = f"Giảm {pct:g}%"
    for row in selected:
        note_parts = list(notes)
        target_status = "ENABLE" if action == "enable" else "DISABLE"
        field = "operation_status" if action != "budget" else "budget"
        old = row["status"] if field == "operation_status" else row["budget"]
        new = target_status if field == "operation_status" else old
        preblocked = []
        if action == "enable" and row["account_status"] not in ("", "STATUS_ENABLE"):
            preblocked.append("TK không hoạt động (DIE): không bật.")
        if field == "operation_status" and str(old) == str(new):
            preblocked.append("Đã ở trạng thái này.")
        if action == "budget":
            editable = row["budget_mode"] != "BUDGET_MODE_INFINITE" and not row["smart_plus"]
            if level == "campaign" and not row["cbo"]:
                editable = False
                preblocked.append("Ngân sách ở cấp nhóm quảng cáo")
            elif row["smart_plus"]:
                preblocked.append("Chưa hỗ trợ sửa ngân sách Smart+.")
            elif row["budget_mode"] == "BUDGET_MODE_INFINITE":
                preblocked.append("Ngân sách không giới hạn.")
            if op == "set":
                parsed = parse_amount(form.get("budget_value"), row["currency"])
                if parsed is None or parsed <= 0:
                    preblocked.append("Số tiền không hợp lệ.")
                    new = old
                else:
                    new = parsed
            elif op == "set_usd":
                import fx

                cur = str(row["currency"] or "").upper()
                if cur not in ("USD",) + fx.TARGETS:
                    preblocked.append(f"Chưa có tỷ giá cho {cur or 'tài khoản này'}. Không quy đổi.")
                    new = old
                else:
                    converted = fx.convert(usd_amount, cur, fx_row)
                    if converted <= 0:
                        preblocked.append(f"{usd_amount:f} USD quy đổi ra 0 {cur}.")
                        new = old
                    else:
                        new = float(converted)
                        if cur == "USD":
                            note_parts.append(f"{usd_amount:f} USD (không quy đổi).")
                        else:
                            rate = fx_row["rates"][cur]
                            note_parts.append(
                                f"{usd_amount:f} USD → {converted:f} {cur} (tỷ giá {rate.normalize():f}, bản v{fx_row['version']}, làm tròn xuống)."
                            )
            elif op in ("inc_pct", "dec_pct") and old:
                factor = (100 + pct) / 100 if op == "inc_pct" else (100 - pct) / 100
                new = _round_money(float(old) * factor, row["currency"])
            if level == "adgroup" and row["budget_mode"] in DAILY_BUDGET_MODES:
                note_parts.append(_effect(row["budget_mode"]))
            elif not preblocked:
                note_parts.append("Có hiệu lực ngay.")
            if _in_lock_window(row["account"]):
                note_parts.append("TikTok không cho sửa ngân sách từ 23:55 đến 00:00 theo giờ tài khoản.")
        elif str(old) == "DISABLE" and str(new) == "ENABLE":
            note_parts.append("Đang tắt, sẽ được bật lại")
        items.append(
            {
                "advertiser_id": row["advertiser_id"],
                "advertiser_name": row["advertiser_name"],
                "currency": row["currency"],
                "level": level,
                "object_id": row["object_id"],
                "object_name": row["object_name"],
                "field": field,
                "old": old,
                "new": new,
                "budget_mode": row["budget_mode"],
                "smart_plus": row["smart_plus"],
                "action": action,
                "budget_op": op,
                "budget_value": form.get("budget_value") or "",
                "fx_version": (fx_row or {}).get("version") if op == "set_usd" else None,
                "op_label": op_label,
                "note": " ".join(part for part in note_parts if part),
                "preblocked": bool(preblocked),
                "preblocked_reasons": preblocked,
            }
        )
    runnable_news = {}
    for item in items:
        if item["field"] == "budget" and not item["preblocked"]:
            runnable_news.setdefault((item["level"], item["currency"]), []).append(item["new"])
    for item in items:
        peers = [value for value in runnable_news.get((item["level"], item["currency"]), []) if value != item["new"]]
        item["peers"] = peers
    if not items:
        return {"plan_error": "Không tìm thấy dòng đã chọn. Hãy đọc lại từ TikTok.", "write_block": block, "plan": {}}, 400
    prepared = prepare(store, "bulk_edit", items, actor)
    return {"plan": _plan_context(store, prepared, action, level, op_label), "write_block": block, "plan_error": ""}, 200


def _load_plan(store, plan_id: str, actor: str, digest: str) -> tuple[dict | None, str]:
    plan = store.get_plan(plan_id)
    if not plan:
        return None, "Không tìm thấy bản xem trước."
    if plan.get("used_at"):
        return None, "Bản xem trước đã được dùng. Hãy tạo bản mới."
    if str(plan.get("actor") or "") != actor or str(plan.get("digest") or "") != digest:
        return None, "Bản xem trước không khớp người dùng hoặc nội dung."
    if str(plan.get("expires_at") or "") <= _now():
        return None, "Bản xem trước đã hết hạn. Hãy chọn lại."
    return plan, ""


def _confirm_ok(plan_rows: list[dict], form, needs: bool) -> str:
    if not needs:
        return ""
    if str(form.get("second_confirm") or "") != "1":
        return "Cần xác nhận lần 2."
    warn_rows = [row for row in plan_rows if row.get("verdict") == "warn" and row.get("field") == "budget"]
    if not warn_rows:
        return ""
    grouped: dict[str, float] = {}
    for row in warn_rows:
        cur = str(row.get("currency") or "")
        grouped[cur] = max(grouped.get(cur, 0.0), float(row["new"]))
    if len(grouped) == 1:
        currency, expected = next(iter(grouped.items()))
        posted = parse_amount(form.get("second_confirm_value"), currency)
        if posted is None or abs(posted - _round_money(expected, currency)) >= 0.001:
            return "Số xác nhận lần 2 không khớp ngân sách mới lớn nhất."
        return ""
    for currency, expected in grouped.items():
        posted = parse_amount(form.get(f"second_confirm_{currency}"), currency)
        if posted is None or abs(posted - _round_money(expected, currency)) >= 0.001:
            return f"Số xác nhận lần 2 không khớp ngân sách mới lớn nhất bằng {currency}."
    return ""


def _index_live(api, advertiser_id: str, level: str) -> dict[str, dict]:
    data = api.adgroup_get(advertiser_id) if level == "adgroup" else api.campaign_get(advertiser_id)
    id_key = "adgroup_id" if level == "adgroup" else "campaign_id"
    return {str(row.get(id_key)): row for row in (data.get("list") or []) if isinstance(row, dict)}


def _current_of(row: dict, field: str):
    if field == "operation_status":
        return row.get("operation_status") or "ENABLE"
    from tiktok_api import effective_budget

    return effective_budget(row)


def _same(field: str, old, current) -> bool:
    if field == "operation_status":
        return str(old or "") == str(current or "")
    try:
        return abs(float(old) - float(current)) < 0.001
    except (TypeError, ValueError):
        return False


def _drift(api, rows: list[dict]) -> list[str]:
    cache: dict[tuple[str, str], dict] = {}
    names = []
    for item in rows:
        if item.get("verdict") == "block":
            continue
        key = (str(item.get("advertiser_id")), str(item.get("level")))
        if key not in cache:
            try:
                cache[key] = _index_live(api, key[0], key[1])
            except TikTokError as exc:
                names.append(redact(str(exc)) or "Không đọc lại được giá trị hiện tại.")
                continue
        live = cache[key].get(str(item.get("object_id")))
        if not live or not _same(item.get("field") or "", item.get("old"), _current_of(live, item.get("field") or "")):
            names.append(str(item.get("object_name") or item.get("object_id")))
    return names


def _stored_rows(items: list[dict]) -> list[dict]:
    return [{"verdict": str(item.get("verdict") or "ok"), "reasons": list(item.get("reasons") or [])} for item in items]


def _reconcile_partial(api, items: list[dict], exc: TikTokPartial) -> dict[str, dict]:
    """20001 trên ngân sách không có danh sách id. Mỗi dòng là chưa xác nhận, rồi GET để đối soát."""
    request_id = exc.request_id or getattr(api, "last_request_id", "") or ""
    out = {}
    for item in items:
        object_id = str(item.get("object_id") or "")
        level = str(item.get("level") or "campaign")
        advertiser_id = str(item.get("advertiser_id") or "")
        try:
            if level == "adgroup":
                rows = api.adgroup_get(advertiser_id).get("list") or []
                key = "adgroup_id"
            elif level == "ad":
                rows = api.ad_get(advertiser_id).get("list") or []
                key = "ad_id"
            else:
                rows = api.campaign_get(advertiser_id).get("list") or []
                key = "campaign_id"
            next((row for row in rows if str(row.get(key) or "") == object_id), None)
        except TikTokError:
            pass
        out[object_id] = {
            "outcome": "ambiguous",
            "tiktok_message": f"chưa xác nhận được {object_id}",
            "request_id": request_id,
        }
    return out


def _send_chunk(api, items: list[dict], store=None, second_confirm: bool = False) -> dict[str, dict]:
    if not items:
        return {}
    sample = items[0]
    ids = [str(item["object_id"]) for item in items]
    stored = _stored_rows(items)
    try:
        import money_gateway

        if sample.get("field") == "operation_status":
            status = str(sample.get("new") or "")
            if status not in ("ENABLE", "DISABLE"):
                raise TikTokError("Trạng thái không hợp lệ.", code=40002)
            data = money_gateway.send_status(
                api,
                sample["advertiser_id"],
                str(sample.get("level") or "campaign"),
                ids,
                status,
                "smart_plus" if sample.get("smart_plus") else "",
                money_gateway.Intent(
                    store=store,
                    kind="enable" if status == "ENABLE" else "disable",
                    advertiser_id=str(sample.get("advertiser_id") or ""),
                    level=str(sample.get("level") or "campaign"),
                    field="operation_status",
                    source="bulk_edit",
                    user_confirmed=bool(second_confirm),
                    stored_rows=stored,
                ),
            )
        elif sample.get("level") == "campaign":
            data = money_gateway.call(
                api,
                "campaign_update",
                sample["advertiser_id"],
                ids[0],
                sample["new"],
                intent=money_gateway.Intent(
                    store=store,
                    kind="budget",
                    advertiser_id=str(sample.get("advertiser_id") or ""),
                    level="campaign",
                    object_id=str(ids[0]),
                    field="budget",
                    currency=str(sample.get("currency") or ""),
                    new_amount=float(sample.get("new") or 0),
                    old_amount=float(sample.get("old") or 0),
                    source="bulk_edit",
                    user_confirmed=bool(second_confirm),
                    stored_rows=stored,
                    plan_id=str(sample.get("plan_id") or ""),
                ),
            )
        else:
            mode = "BUDGET_MODE_DAY" if sample.get("budget_mode") in DAILY_BUDGET_MODES else "BUDGET_MODE_TOTAL"
            data = money_gateway.call(
                api,
                "adgroup_budgets_update",
                sample["advertiser_id"],
                mode,
                [{"adgroup_id": item["object_id"], "budget": item["new"]} for item in items],
                intent=money_gateway.Intent(
                    store=store,
                    kind="budget",
                    advertiser_id=str(sample.get("advertiser_id") or ""),
                    level="adgroup",
                    field="budget",
                    currency=str(sample.get("currency") or ""),
                    budget_mode=mode,
                    amounts=[(float(item.get("new") or 0), float(item.get("old") or 0)) for item in items],
                    source="bulk_edit",
                    user_confirmed=bool(second_confirm),
                    stored_rows=stored,
                ),
            )
    except money_gateway.MoneyRefused as exc:
        return {object_id: {"outcome": "blocked", "tiktok_message": str(exc)} for object_id in ids}
    except TikTokPartial as exc:
        if sample.get("field") != "operation_status":
            return _reconcile_partial(api, items, exc)
        data = exc.data
    except TikTokError as exc:
        outcome = "ambiguous" if exc.ambiguous else "error"
        return {
            object_id: {
                "outcome": outcome,
                "tiktok_code": "" if exc.code is None else str(exc.code),
                "tiktok_message": redact(str(exc)),
                "request_id": exc.request_id or "",
            }
            for object_id in ids
        }
    request_id = getattr(api, "last_request_id", "") or ""
    out = {}
    if sample.get("field") == "operation_status":
        kind = "adgroup" if sample.get("level") == "adgroup" else "campaign"
        if sample.get("level") == "ad":
            kind = "ad"
        confirmed = set(confirmed_ids(kind, data if isinstance(data, dict) else {}))
        label = "chưa tắt được" if str(sample.get("new") or "").upper() == "DISABLE" else "chưa xác nhận được"
        for object_id in ids:
            if object_id in confirmed:
                out[object_id] = {"outcome": "success", "request_id": request_id}
            else:
                out[object_id] = {"outcome": "ambiguous", "tiktok_message": f"{label} {object_id}", "request_id": request_id}
        return out
    for object_id in ids:
        out[object_id] = {"outcome": "success", "request_id": request_id}
    return out


def _deliver(api, items: list[dict], store=None, second_confirm: bool = False) -> dict[str, dict]:
    out: dict[str, dict] = {}
    size = 1 if items and items[0].get("level") == "campaign" and items[0].get("field") == "budget" else BATCH
    chunks = [items[index : index + size] for index in range(0, len(items), size)]
    for index, chunk in enumerate(chunks):
        if index:
            pause_between_batches()
        locked = ""
        if store is not None:
            from guard import authorize_money_write

            locked = authorize_money_write([], confirmed=True, store=store)
        if locked:
            for item in chunk:
                out[str(item.get("object_id"))] = {"outcome": "blocked", "tiktok_message": locked}
            continue
        out.update(_send_chunk(api, chunk, store, second_confirm=second_confirm))
    return out


def execute_plan(store, api, form, actor: str) -> tuple[str, dict, int]:
    import guard as guard_mod

    plan_id = (form.get("plan_id") or "").strip()
    digest = (form.get("digest") or "").strip()
    plan, problem = _load_plan(store, plan_id, actor, digest)
    rows = json.loads(plan["items_json"]) if plan else []
    action = (rows[0].get("action") if rows else "") or ""
    level = (rows[0].get("level") if rows else "") or "campaign"
    op_label = (rows[0].get("op_label") if rows else "") or ""
    advertisers = [str(row.get("advertiser_id") or "") for row in rows]
    block = write_block(store, advertisers)
    base = {
        "plan": _plan_context(store, {"plan_id": plan_id, "digest": digest, "rows": rows, "needs_second_confirm": bool(plan and plan.get("needs_second_confirm")), "warn_count": sum(1 for row in rows if row.get("verdict") == "warn"), "blocked_count": sum(1 for row in rows if row.get("verdict") == "block")}, action, level, op_label)
        if plan
        else {},
        "write_block": block,
    }
    verdicts = [guard_mod.Verdict(str(row.get("verdict") or "ok"), list(row.get("reasons") or [])) for row in rows]
    refusal = guard_mod.authorize_money_write(
        [item for item in verdicts if item.status != "block"],
        confirmed=str(form.get("second_confirm") or "") == "1",
        store=store,
    )
    if plan and refusal:
        base["plan_error"] = refusal
        status = 403 if "tài khoản thật" in refusal else 400
        return "preview", base, status
    if problem:
        base["plan_error"] = problem
        return "preview", base, 409
    if block:
        base["plan_error"] = block
        base["write_block"] = block
        return "preview", base, 403
    drifted = _drift(api, rows)
    if drifted:
        base["plan_error"] = "Giá trị trên TikTok đã đổi so với bản xem trước. Hãy xem trước lại: " + ", ".join(drifted[:8])
        return "preview", base, 409
    needs = bool(int(plan.get("needs_second_confirm") or 0))
    confirm_problem = _confirm_ok(rows, form, needs)
    if confirm_problem:
        base["plan_error"] = confirm_problem
        return "preview", base, 400
    sent: dict[str, dict] = {}
    order: list[str] = []

    def runner(item: dict) -> dict:
        key = (
            str(item.get("advertiser_id")),
            str(item.get("field")),
            str(item.get("level")),
            bool(item.get("smart_plus")),
            str(item.get("new") if item.get("field") == "operation_status" else item.get("budget_mode")),
        )
        if key not in sent:
            if order:
                pause_between_batches()
                from guard import authorize_money_write

                locked = authorize_money_write([], confirmed=True, store=store)
                if locked:
                    blocked = {"outcome": "blocked", "tiktok_message": locked}
                    for member in rows:
                        if member.get("verdict") == "block":
                            continue
                        same = (
                            str(member.get("advertiser_id")),
                            str(member.get("field")),
                            str(member.get("level")),
                            bool(member.get("smart_plus")),
                            str(member.get("new") if member.get("field") == "operation_status" else member.get("budget_mode")),
                        ) == key
                        if not same:
                            continue
                        mapping = sent.setdefault(key, {})
                        mapping[str(member.get("object_id"))] = blocked
                    return sent[key].get(str(item.get("object_id"))) or blocked
            order.append(key[0])
            members = [
                row
                for row in rows
                if row.get("verdict") != "block"
                and (
                    str(row.get("advertiser_id")),
                    str(row.get("field")),
                    str(row.get("level")),
                    bool(row.get("smart_plus")),
                    str(row.get("new") if row.get("field") == "operation_status" else row.get("budget_mode")),
                )
                == key
            ]
            fresh = []
            mapping = {}
            live_cache: dict[tuple[str, str], dict] = {}
            for member in members:
                cache_key = (str(member.get("advertiser_id")), str(member.get("level")))
                if cache_key not in live_cache:
                    try:
                        live_cache[cache_key] = _index_live(api, cache_key[0], cache_key[1])
                    except TikTokError as exc:
                        mapping[str(member.get("object_id"))] = {
                            "outcome": "error",
                            "tiktok_message": redact(str(exc)),
                            "request_id": exc.request_id or "",
                        }
                        continue
                live = live_cache[cache_key].get(str(member.get("object_id")))
                if not live or not _same(member.get("field") or "", member.get("old"), _current_of(live, member.get("field") or "")):
                    mapping[str(member.get("object_id"))] = {
                        "outcome": "skipped",
                        "tiktok_message": "Giá trị đã đổi so với bản xem trước. Hãy xem trước lại.",
                    }
                    continue
                fresh.append(member)
            mapping.update(_deliver(api, fresh, store, second_confirm=second_confirm))
            sent[key] = mapping
        return sent[key].get(str(item.get("object_id"))) or {"outcome": "error", "tiktok_message": "Không có kết quả."}

    second_confirm = str(form.get("second_confirm") or "") == "1"
    result = run_plan(store, plan_id, actor, digest, second_confirm, runner)
    if not result.get("ok"):
        base["plan_error"] = result.get("error") or "Không chạy được bản xem trước."
        status = 400 if "lần 2" in base["plan_error"] or "Live" in base["plan_error"] else 409
        return "preview", base, status
    for item in rows:
        if item.get("verdict") != "block":
            continue
        store.log_change(
            actor=actor,
            source="bulk_edit",
            mode=effective_mode(),
            advertiser_id=item.get("advertiser_id") or "",
            level=item.get("level") or "",
            object_id=item.get("object_id") or "",
            field=item.get("field") or "",
            old_value=item.get("old"),
            new_value=item.get("new"),
            outcome="blocked",
            guard_status="block",
            guard_reasons=" | ".join(item.get("reasons") or []),
            plan_id=plan_id,
        )
    return "redirect", {"plan_id": plan_id}, 302


def result_context(store, plan_id: str) -> tuple[dict, int]:
    plan = store.get_plan(plan_id)
    logs = store.list_changes({"plan_id": plan_id}, limit=500, offset=0)
    if not logs:
        return {"result_error": "Không thấy kết quả của bản xem trước này.", "result": {}}, 404
    items = []
    if plan:
        try:
            items = json.loads(plan.get("items_json") or "[]")
        except json.JSONDecodeError:
            items = []
    meta = {str(item.get("object_id")): item for item in items}
    names = {}
    for row in store.list_campaign_cache():
        names[(str(row["advertiser_id"]), str(row["object_id"]))] = row.get("name") or ""
    view = []
    for row in reversed(logs):
        item = meta.get(str(row.get("object_id"))) or {}
        mode = item.get("budget_mode") or ""
        reason = ""
        message = str(row.get("tiktok_message") or "")
        if row.get("outcome") == "success" and row.get("field") == "budget":
            if (item.get("level") or row.get("level")) == "adgroup" and mode in DAILY_BUDGET_MODES:
                reason = _effect(mode)
            else:
                reason = "Có hiệu lực ngay."
        elif row.get("outcome") == "ambiguous":
            reason = "TikTok không trả lời rõ. Không tự thử lại."
        elif row.get("outcome") == "blocked":
            if "tài khoản thật" in message or "tài khoản thật" in str(row.get("guard_reasons") or ""):
                reason = "Bị khoá ghi thật."
                message = ""
            else:
                reason = row.get("guard_reasons") or "Bị khoá ghi thật."
        elif row.get("guard_reasons"):
            reason = row.get("guard_reasons") or ""
        elif row.get("outcome") == "error":
            reason = "TikTok từ chối thay đổi này."
        view.append(
            {
                "advertiser_id": row.get("advertiser_id") or "",
                "advertiser_name": item.get("advertiser_name") or row.get("advertiser_id"),
                "currency": item.get("currency") or "?",
                "level": row.get("level") or item.get("level") or "campaign",
                "object_id": row.get("object_id") or "",
                "object_name": item.get("object_name") or names.get((str(row.get("advertiser_id")), str(row.get("object_id")))) or row.get("object_id"),
                "field": row.get("field") or "",
                "old": row.get("old_value"),
                "new": row.get("new_value"),
                "outcome": row.get("outcome") or "",
                "reason": reason,
                "tiktok_code": row.get("tiktok_code") or "",
                "tiktok_message": message,
                "request_id": row.get("request_id") or "",
            }
        )
    sample = items[0] if items else {}
    return {
        "result": {
            "plan_id": plan_id,
            "action": sample.get("action") or "",
            "level": sample.get("level") or "campaign",
            "op_label": sample.get("op_label") or "",
            "finished_at": vn_text(max(str(row.get("created_at") or "") for row in logs), local=True),
            "running": False,
            "rows": view,
        }
    }, 200


def retry_preview(store, api, form, actor: str) -> tuple[dict, int]:
    block = write_block(store)
    if block:
        return {"plan_error": block, "write_block": block, "plan": {}}, 403
    plan_id = (form.get("plan_id") or "").strip()
    logs = store.list_changes({"plan_id": plan_id}, limit=500, offset=0)
    errors = {str(row.get("object_id")) for row in logs if row.get("outcome") == "error"}
    posted = _parse_items(form.getlist("items") if hasattr(form, "getlist") else [])
    chosen = [(advertiser, object_id) for advertiser, object_id in posted if object_id in errors]
    plan = store.get_plan(plan_id)
    items = []
    if plan:
        try:
            items = json.loads(plan.get("items_json") or "[]")
        except json.JSONDecodeError:
            items = []
    sample = items[0] if items else {}
    if not chosen or not sample:
        return {"plan_error": "Không có dòng lỗi nào để thử lại.", "write_block": "", "plan": {}}, 400
    rebuilt = {
        "level": sample.get("level") or "campaign",
        "action": sample.get("action") or "enable",
        "budget_op": sample.get("budget_op") or "",
        "budget_value": sample.get("budget_value") or "",
        "items": [f"{advertiser}:{object_id}" for advertiser, object_id in chosen],
    }

    class _Form(dict):
        def getlist(self, key):
            value = self.get(key) or []
            return value if isinstance(value, list) else [value]

    return build_preview(store, api, _Form(rebuilt), actor)
