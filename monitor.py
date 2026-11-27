"""Luật giám sát chi tiêu. Trần cứng luôn có hiệu lực, kể cả chế độ full-auto.

Không gửi access token cho LLM. Chỉ gửi số liệu đã tổng hợp.
"""

from __future__ import annotations

import json
import math
import urllib.request
from dataclasses import dataclass

from appconfig import env, normalize_telegram_api


@dataclass
class Caps:
    max_budget_change_pct_per_action: float = 20
    max_budget_change_pct_per_24h: float = 50
    max_actions_per_10min: int = 5


MODES = ("dry_run", "ask", "auto_limited", "full_auto")
HARD_ACTION_PCT = 30.0
HARD_DAY_PCT = 100.0
HARD_COUNT = 20


def _bounded(value, default, hard, cast):
    try:
        number = cast(value)
    except (TypeError, ValueError):
        raise ValueError("Trần an toàn phải là số dương.") from None
    if isinstance(number, float) and not math.isfinite(number):
        raise ValueError("Trần an toàn phải là số hữu hạn.")
    if number <= 0:
        raise ValueError("Trần an toàn phải lớn hơn 0.")
    return cast(min(number, hard))


def parse_caps(form) -> Caps:
    return Caps(
        max_budget_change_pct_per_action=_bounded(form.get("max_action"), 20, HARD_ACTION_PCT, float),
        max_budget_change_pct_per_24h=_bounded(form.get("max_day"), 50, HARD_DAY_PCT, float),
        max_actions_per_10min=int(_bounded(form.get("max_count"), 5, HARD_COUNT, float)),
    )


class DiagnosisProvider:
    def diagnose(self, summary: dict) -> str:
        raise NotImplementedError


class RuleTextProvider(DiagnosisProvider):
    def diagnose(self, summary: dict) -> str:
        return (
            f"Tài khoản {summary.get('advertiser_id')} kích hoạt luật {summary.get('rule')}: "
            f"spend {summary.get('spend')} (kỳ trước {summary.get('prev_spend')}), "
            f"CPA {summary.get('cpa')}, ROAS {summary.get('roas')}. "
            f"Đề xuất: {summary.get('action')} {summary.get('percent')}%."
        )


class OpenAIProvider(DiagnosisProvider):
    def __init__(self, api_key: str, model: str = "gpt-4o-mini", base: str = "https://api.openai.com/v1"):
        self.api_key = api_key
        self.model = model
        self.base = base.rstrip("/")

    def diagnose(self, summary: dict) -> str:
        # Chỉ số liệu tổng hợp. Không có token, secret, cookie.
        safe = {key: summary.get(key) for key in ("advertiser_id", "rule", "spend", "prev_spend", "cpa", "roas", "action", "percent")}
        body = json.dumps(
            {
                "model": self.model,
                "messages": [
                    {"role": "system", "content": "Bạn là trợ lý media buyer. Viết 2 câu tiếng Việt giải thích số liệu. Không xin thêm bí mật."},
                    {"role": "user", "content": json.dumps(safe, ensure_ascii=False)},
                ],
            }
        ).encode()
        req = urllib.request.Request(
            self.base + "/chat/completions",
            data=body,
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            payload = json.loads(resp.read().decode())
        return payload["choices"][0]["message"]["content"]


def provider_from_env() -> DiagnosisProvider:
    key = env("ADFLOW_OPENAI_API_KEY", "")
    if key:
        return OpenAIProvider(key, model=env("ADFLOW_OPENAI_MODEL", "gpt-4o-mini"))
    return RuleTextProvider()


def load_caps(store) -> Caps:
    raw = store.get_setting("monitor_caps", "")
    if not raw:
        return Caps()
    data = json.loads(raw)
    try:
        return Caps(
            max_budget_change_pct_per_action=_bounded(data.get("max_budget_change_pct_per_action", 20), 20, HARD_ACTION_PCT, float),
            max_budget_change_pct_per_24h=_bounded(data.get("max_budget_change_pct_per_24h", 50), 50, HARD_DAY_PCT, float),
            max_actions_per_10min=int(_bounded(data.get("max_actions_per_10min", 5), 5, HARD_COUNT, float)),
        )
    except ValueError:
        return Caps()


def save_caps(store, caps: Caps) -> None:
    store.set_setting(
        "monitor_caps",
        json.dumps(
            {
                "max_budget_change_pct_per_action": caps.max_budget_change_pct_per_action,
                "max_budget_change_pct_per_24h": caps.max_budget_change_pct_per_24h,
                "max_actions_per_10min": caps.max_actions_per_10min,
            }
        ),
    )


def triggered(rule: dict, metrics: dict) -> bool:
    metric = rule["metric"]
    threshold = float(rule["threshold"])
    if metric == "spend_spike":
        prev = float(metrics.get("prev_spend") or 0)
        spend = float(metrics.get("spend") or 0)
        return prev > 0 and spend >= prev * (1 + threshold / 100)
    if metric == "cpa":
        return float(metrics.get("cpa") or 0) > threshold
    if metric == "roas":
        return float(metrics.get("roas") or 0) < threshold
    return False


def evaluate_rule(rule: dict, metrics: dict, caps: Caps, *, emergency: bool, actions_10m: int, changed_24h: float) -> dict:
    """Quyết định một hành động. Không gọi API."""
    try:
        percent = float(rule.get("action_percent") or 0)
    except (TypeError, ValueError):
        percent = 0
    if not math.isfinite(percent) or percent < 0:
        percent = 0
    decision = {
        "fire": triggered(rule, metrics),
        "status": "skip",
        "reason": "",
        "percent": percent,
        "execute": False,
    }
    if not decision["fire"]:
        decision["reason"] = "Không chạm ngưỡng."
        return decision
    if emergency:
        decision["status"] = "blocked"
        decision["reason"] = "Đang dừng khẩn cấp."
        return decision
    mode = rule.get("mode") or "dry_run"
    action = rule.get("action") or "notify_only"
    if action in ("decrease_budget", "increase_budget"):
        if percent > caps.max_budget_change_pct_per_action:
            decision["status"] = "blocked"
            decision["reason"] = "Vượt trần % mỗi lần."
            return decision
        if changed_24h + percent > caps.max_budget_change_pct_per_24h:
            decision["status"] = "blocked"
            decision["reason"] = "Vượt trần % trong 24 giờ."
            return decision
    if actions_10m >= caps.max_actions_per_10min and action != "notify_only":
        decision["status"] = "blocked"
        decision["reason"] = "Vượt số hành động trong 10 phút."
        return decision
    if mode == "dry_run":
        decision["status"] = "dry_run"
        decision["reason"] = "Chỉ ghi nhận, không gọi API."
        return decision
    if mode == "ask":
        decision["status"] = "pending"
        decision["reason"] = "Chờ duyệt Telegram hoặc trên màn hình."
        return decision
    # auto_limited và full_auto đều bị trần cứng chặn ở trên.
    decision["status"] = "executed"
    decision["execute"] = True
    decision["reason"] = "Trong trần, thực hiện."
    return decision


def send_telegram_message(token: str, chat_id: str, text: str, api_base: str = "https://api.telegram.org", reply_markup: dict | None = None) -> dict:
    """Tin nhắn thường. Telegram không đọc body của webhook, nên lỗi phải gửi bằng sendMessage."""
    api_base = normalize_telegram_api(api_base)
    if not token or not chat_id or not text:
        return {"ok": False, "skipped": True}
    payload: dict = {"chat_id": chat_id, "text": text[:4000]}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    body = json.dumps(payload).encode()
    url = api_base.rstrip("/") + f"/bot{token}/sendMessage"
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode())


def notify_telegram(token: str, chat_id: str, text: str, action_id: int, api_base: str = "https://api.telegram.org") -> dict:
    if not token or not chat_id:
        return {"ok": False, "skipped": True}
    return send_telegram_message(
        token,
        chat_id,
        text,
        api_base=api_base,
        reply_markup={
            "inline_keyboard": [
                [
                    {"text": "Duyệt", "callback_data": f"approve:{action_id}"},
                    {"text": "Từ chối", "callback_data": f"reject:{action_id}"},
                ]
            ]
        },
    )
