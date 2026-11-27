"""Khung xem trước và xác nhận. M1 chưa gắn UI bulk."""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timedelta

from appconfig import effective_mode
from guard import Verdict, check_budget, load_guard
from tiktok_api import TikTokError


def _canonical(rows: list) -> str:
    return json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(rows: list) -> str:
    return hashlib.sha256(_canonical(rows).encode("utf-8")).hexdigest()


def prepare(store, kind: str, items: list[dict], actor: str) -> dict:
    config = load_guard(store)
    rows = []
    blocked = 0
    warned = 0
    for item in items:
        if item.get("preblocked"):
            verdict = Verdict("block", [str(part) for part in (item.get("preblocked_reasons") or ["Bị chặn."])])
        elif item.get("field") == "budget":
            from guard import currency_block

            cur = str(item.get("currency") or "").strip().upper()
            problem = currency_block(item.get("advertiser_id") or "", cur)
            if problem:
                verdict = Verdict("block", [problem])
            else:
                verdict = check_budget(
                    config,
                    str(item.get("level") or "adgroup"),
                    cur,
                    item.get("new"),
                    old=item.get("old"),
                    peers=item.get("peers") or (),
                )
        else:
            verdict = Verdict("ok", [])
        row = dict(item)
        row["verdict"] = verdict.status
        row["reasons"] = list(verdict.reasons)
        rows.append(row)
        if verdict.status == "block":
            blocked += 1
        elif verdict.status == "warn":
            warned += 1
    plan_id = secrets.token_urlsafe(16)
    digest = _digest(rows)
    expires = (datetime.now() + timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S")
    store.create_plan(plan_id, actor, kind, _canonical(rows), digest, warned > 0, expires)
    return {
        "plan_id": plan_id,
        "digest": digest,
        "rows": rows,
        "blocked_count": blocked,
        "warn_count": warned,
        "needs_second_confirm": warned > 0,
    }


def _fresh_refusal(store, rows: list[dict], second_confirm: bool) -> str:
    """Đọc lại trần và mức tối thiểu hiện tại trước khi consume. Block không bị xác nhận ghi đè."""
    from guard import authorize_money_write, check_budget, load_guard

    config = load_guard(store)
    verdicts = []
    for item in rows:
        if item.get("field") != "budget":
            verdicts.append(item.get("verdict") or "ok")
            continue
        verdict = check_budget(
            config,
            str(item.get("level") or "adgroup"),
            str(item.get("currency") or "").strip().upper(),
            item.get("new"),
            old=item.get("old"),
            peers=item.get("peers") or (),
        )
        verdicts.append(verdict)
        if verdict.status == "block" and item.get("verdict") != "block":
            return "Budget Guard chặn: " + " ".join(verdict.reasons)
        if verdict.status == "warn" and (item.get("verdict") != "warn" or list(item.get("reasons") or []) != list(verdict.reasons)):
            return "Có cảnh báo Budget Guard mới. Hãy xem trước lại và xác nhận lần 2."
    fresh = [verdict for verdict in verdicts if hasattr(verdict, "status") and verdict.status != "block"]
    return authorize_money_write(fresh, confirmed=second_confirm, store=store)


def execute(store, plan_id: str, actor: str, digest: str, second_confirm: bool, runner) -> dict:
    from guard import live_bulk_locked

    if live_bulk_locked(store):
        return {"ok": False, "error": "Ghi trên tài khoản thật đang tắt. Quản trị viên bật ở Cài đặt → Ghi trên tài khoản thật."}
    preview = store.get_plan(plan_id)
    if preview and int(preview.get("needs_second_confirm") or 0) and not second_confirm:
        return {"ok": False, "error": "Cần xác nhận lần 2."}
    rows_now = json.loads((preview or {}).get("items_json") or "[]")
    fresh = _fresh_refusal(store, rows_now, second_confirm)
    if fresh:
        return {"ok": False, "error": fresh}
    consumed = store.consume_plan(
        plan_id,
        actor,
        digest,
        before_commit=lambda: _fresh_refusal(store, rows_now, second_confirm),
    )
    if consumed and consumed.get("_guard_refusal"):
        return {"ok": False, "error": consumed["_guard_refusal"]}
    if not consumed:
        return {"ok": False, "error": "Kế hoạch không dùng được."}
    rows = json.loads(consumed.get("items_json") or "[]")
    mode = effective_mode()
    results = []
    for item in rows:
        if item.get("verdict") == "block":
            continue
        try:
            outcome = runner(item)
        except TikTokError as exc:
            store.log_change(
                actor=actor,
                source=consumed.get("kind") or "web",
                mode=mode,
                advertiser_id=item.get("advertiser_id") or "",
                level=item.get("level") or "",
                object_id=item.get("object_id") or "",
                field=item.get("field") or "",
                old_value=item.get("old") or "",
                new_value=item.get("new") or "",
                currency=item.get("currency") or "",
                outcome="ambiguous" if exc.ambiguous else "error",
                guard_status=item.get("verdict") or "",
                guard_reasons=" | ".join(item.get("reasons") or []),
                tiktok_code="" if exc.code is None else str(exc.code),
                tiktok_message=str(exc),
                request_id=exc.request_id or "",
                plan_id=plan_id,
            )
            results.append({"ok": False, "outcome": "error"})
            continue
        payload = outcome if isinstance(outcome, dict) else {}
        store.log_change(
            actor=actor,
            source=consumed.get("kind") or "web",
            mode=mode,
            advertiser_id=item.get("advertiser_id") or "",
            level=item.get("level") or "",
            object_id=item.get("object_id") or "",
            field=item.get("field") or "",
            old_value=item.get("old") or "",
            new_value=item.get("new") or "",
            currency=item.get("currency") or "",
            outcome=str(payload.get("outcome") or "success"),
            guard_status=item.get("verdict") or "",
            guard_reasons=" | ".join(item.get("reasons") or []),
            tiktok_code=str(payload.get("tiktok_code") or ""),
            tiktok_message=str(payload.get("tiktok_message") or ""),
            request_id=str(payload.get("request_id") or ""),
            plan_id=plan_id,
        )
        results.append({"ok": True, "outcome": payload.get("outcome") or "success"})
    return {"ok": True, "results": results}
