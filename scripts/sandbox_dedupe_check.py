#!/usr/bin/env python3
"""Tạo một campaign DISABLE trên sandbox, gửi lại đúng request_id, rồi xoá.

Chỉ chạy khi API base là sandbox-ads.tiktok.com. Token lấy từ
ADFLOW_SANDBOX_ACCESS_TOKEN, advertiser từ ADFLOW_SANDBOX_ADVERTISER_IDS.
Không in token.
"""

from __future__ import annotations

import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from appconfig import env
from redact import redact
from tiktok_api import TikTokAPI, TikTokError

SANDBOX_HOST = "sandbox-ads.tiktok.com"
FIXED_REQUEST_ID = "7300000000000004242"


def _base_url() -> str:
    return (env("ADFLOW_API_BASE") or "https://sandbox-ads.tiktok.com/open_api/v1.3").rstrip("/")


def _refuse_unless_sandbox(base: str) -> None:
    host = (urlparse(base).hostname or "").lower()
    if host != SANDBOX_HOST:
        print("Từ chối: chỉ chạy khi API base là sandbox-ads.tiktok.com.", file=sys.stderr)
        raise SystemExit(2)


def main() -> int:
    base = _base_url()
    _refuse_unless_sandbox(base)
    token = (env("ADFLOW_SANDBOX_ACCESS_TOKEN") or "").strip()
    raw_ids = env("ADFLOW_SANDBOX_ADVERTISER_IDS") or ""
    advertiser_id = next((part.strip() for part in raw_ids.replace(";", ",").split(",") if part.strip()), "")
    if not token or not advertiser_id:
        print("Thiếu ADFLOW_SANDBOX_ACCESS_TOKEN hoặc ADFLOW_SANDBOX_ADVERTISER_IDS.", file=sys.stderr)
        return 2
    body = {
        "advertiser_id": advertiser_id,
        "campaign_name": "adflow-sandbox-dedupe-check",
        "objective_type": "TRAFFIC",
        "budget_mode": "BUDGET_MODE_INFINITE",
        "operation_status": "DISABLE",
        "request_id": FIXED_REQUEST_ID,
    }
    api = TikTokAPI(base, token)
    import money_gateway

    intent = money_gateway.Intent(kind="create", advertiser_id=advertiser_id, level="campaign", field="create", source="sandbox_script")
    try:
        first = money_gateway.call(api, "campaign_create", dict(body), intent=intent)
        second = money_gateway.call(api, "campaign_create", dict(body), intent=intent)
    except TikTokError as exc:
        print(redact(f"Tạo campaign thất bại: {exc}", token), file=sys.stderr)
        return 1
    first_id = str(first.get("campaign_id") or "")
    second_id = str(second.get("campaign_id") or "")
    same = bool(first_id) and first_id == second_id
    print(f"campaign_id lần 1: {first_id}")
    print(f"campaign_id lần 2: {second_id}")
    print("trùng request_id: có" if same else "trùng request_id: không")
    cleanup_id = first_id or second_id
    if cleanup_id:
        try:
            money_gateway.send_status(
                api,
                advertiser_id,
                "campaign",
                [cleanup_id],
                "DELETE",
                "",
                money_gateway.Intent(
                    kind="delete",
                    advertiser_id=advertiser_id,
                    level="campaign",
                    object_id=cleanup_id,
                    user_confirmed=True,
                    source="sandbox_script",
                ),
            )
            print("đã xoá campaign kiểm tra")
        except TikTokError as exc:
            print(redact(f"không xoá được campaign kiểm tra: {exc}", token), file=sys.stderr)
    return 0 if same else 1


if __name__ == "__main__":
    raise SystemExit(main())
