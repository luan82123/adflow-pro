"""Máy chủ giả lập TikTok Business API v1.3. Cùng envelope {code, message, request_id, data}."""

from __future__ import annotations

import itertools
import json
import re
import threading
import time
import uuid
from copy import deepcopy
from pathlib import Path

import builder
from appconfig import env, note_number
from flask import Flask, Response, jsonify, request

_ids = itertools.count(1000)
_lock = threading.Lock()


def _new_id(prefix: str) -> str:
    return f"{prefix}{next(_ids)}"


def _request_ttl() -> float:
    """TikTok cache request_id khoảng 10 giây. ADFLOW_MOCK_REQUEST_TTL đổi được; âm = giữ mãi."""
    raw = (env("ADFLOW_MOCK_REQUEST_TTL", "") or "").strip()
    if not raw:
        return 10.0
    try:
        return float(raw)
    except (TypeError, ValueError):
        note_number("ADFLOW_MOCK_REQUEST_TTL", "Bỏ qua ADFLOW_MOCK_REQUEST_TTL không hợp lệ, dùng 10.")
        return 10.0


def _seed() -> dict:
    bcs = [
        {"bc_id": "7100000000000001001", "name": "BC Hà Nội Agency", "verification_status": "VERIFIED"},
        {"bc_id": "7100000000000001002", "name": "BC Hồ Chí Minh Performance", "verification_status": "VERIFIED"},
        {"bc_id": "7100000000000001003", "name": "BC Đà Nẵng Local", "verification_status": "UNVERIFIED"},
    ]
    accounts = [
        ("7200000000000002001", "7100000000000001001", "TKQC Hà Nội - Thời trang", "STATUS_ENABLE", 12500000),
        ("7200000000000002002", "7100000000000001001", "TKQC Hà Nội - Làm đẹp", "STATUS_ENABLE", 8400000),
        ("7200000000000002003", "7100000000000001002", "TKQC HCM - Chuyển đổi web", "STATUS_ENABLE", 22100000),
        ("7200000000000002004", "7100000000000001002", "TKQC HCM - Lead form", "STATUS_ENABLE", 5600000),
        ("7200000000000002005", "7100000000000001002", "TKQC HCM - Ứng dụng", "STATUS_LIMIT", 900000),
        ("7200000000000002006", "7100000000000001003", "TKQC Đà Nẵng - Du lịch", "STATUS_ENABLE", 3100000),
        ("7200000000000002007", "7100000000000001003", "TKQC Đà Nẵng - F&B", "STATUS_ENABLE", 1750000),
        ("7200000000000002008", "7100000000000001001", "TKQC Thử nghiệm FAIL", "STATUS_ENABLE", 500000),
        ("7200000000000002099", "", "TKQC không thuộc BC", "STATUS_ENABLE", 250000),
        ("7200000000000002010", "7100000000000001002", "ZZ TKQC USD Spark", "STATUS_ENABLE", 400),
        ("7200000000000002011", "7100000000000001002", "ZZ TKQC GBP", "STATUS_ENABLE", 300),
        ("7200000000000002012", "7100000000000001003", "ZZ TKQC EUR", "STATUS_ENABLE", 280),
    ]
    advertisers = []
    for adv_id, bc_id, name, status, balance in accounts:
        advertisers.append(
            {
                "advertiser_id": adv_id,
                "bc_id": bc_id,
                "bc_ids": [bc_id] if bc_id else [],
                "name": name,
                "advertiser_name": name,
                "status": status,
                "currency": {"7200000000000002010": "USD", "7200000000000002011": "GBP", "7200000000000002012": "EUR"}.get(adv_id, "VND"),
                "balance": balance,
                "timezone": "Asia/Ho_Chi_Minh",
            }
        )
    for row in advertisers:
        if row["advertiser_id"] == "7200000000000002001":
            row["bc_ids"] = ["7100000000000001001", "7100000000000001002"]
    def _events(*codes: str) -> list[dict]:
        return [{"event_id": code.lower(), "event_type": code, "optimization_event": code, "name": code} for code in codes]

    pixels = [
        {"pixel_id": "7300000000000003001", "pixel_code": "PIXELHANOI", "pixel_name": "Pixel Thời trang HN", "bc_id": "7100000000000001001", "advertiser_id": "7200000000000002001", "events": _events("COMPLETE_PAYMENT", "ADD_TO_CART", "ON_WEB_DETAIL")},
        {"pixel_id": "7300000000000003099", "pixel_code": "PIXELSHARED", "pixel_name": "Pixel chung Hà Nội", "bc_id": "7100000000000001001", "advertiser_id": "7200000000000002001", "events": _events("COMPLETE_PAYMENT", "ADD_TO_CART", "FORM")},
        {"pixel_id": "7300000000000003002", "pixel_code": "PIXELHCM", "pixel_name": "Pixel Web HCM", "bc_id": "7100000000000001002", "advertiser_id": "7200000000000002003", "events": _events("SHOPPING", "ADD_TO_CART", "BUTTON")},
        {"pixel_id": "7300000000000003003", "pixel_code": "PIXELDN", "pixel_name": "Pixel Du lịch ĐN", "bc_id": "7100000000000001003", "advertiser_id": "7200000000000002006", "events": _events("COMPLETE_PAYMENT", "ON_WEB_DETAIL")},
        {"pixel_id": "7300000000000003004", "pixel_code": "PIXELLEAD", "pixel_name": "Pixel Lead HCM", "bc_id": "7100000000000001002", "advertiser_id": "7200000000000002004", "events": _events("FORM", "ON_WEB_REGISTER", "CONSULT")},
        {"pixel_id": "7300000000000003999", "pixel_code": "PIXELBOTH", "pixel_name": "Pixel dùng chung", "bc_id": "7100000000000001001", "advertiser_id": "7200000000000002001", "events": _events("COMPLETE_PAYMENT")},
        {"pixel_id": "7300000000000003010", "pixel_code": "PIXELUSD", "pixel_name": "Pixel USD Spark", "bc_id": "7100000000000001002", "advertiser_id": "7200000000000002010", "events": _events("COMPLETE_PAYMENT")},
        {"pixel_id": "7300000000000003011", "pixel_code": "PIXELGBP", "pixel_name": "Pixel GBP", "bc_id": "7100000000000001002", "advertiser_id": "7200000000000002011", "events": _events("COMPLETE_PAYMENT")},
        {"pixel_id": "7300000000000003012", "pixel_code": "PIXELEUR", "pixel_name": "Pixel EUR", "bc_id": "7100000000000001003", "advertiser_id": "7200000000000002012", "events": _events("COMPLETE_PAYMENT")},
    ]
    identities = []
    for adv in advertisers:
        if adv["advertiser_id"] == "7200000000000002010":
            identities.append(
                {
                    "identity_id": "AUTH_USD_1",
                    "advertiser_id": adv["advertiser_id"],
                    "identity_type": "AUTH_CODE",
                    "display_name": "Spark USD",
                    "identity_authorized_bc_id": "",
                }
            )
            continue
        identities.append(
            {
                "identity_id": "ID" + adv["advertiser_id"][-4:],
                "advertiser_id": adv["advertiser_id"],
                "identity_type": "CUSTOMIZED_USER",
                "display_name": adv["name"].split(" - ")[-1],
            }
        )
        identities.append(
            {
                "identity_id": "TT" + adv["advertiser_id"][-4:],
                "advertiser_id": adv["advertiser_id"],
                "identity_type": "TT_USER",
                "display_name": "Shop " + adv["name"].split(" - ")[-1],
            }
        )
    identities.append(
        {
            "identity_id": "BC_SPARK_HN",
            "advertiser_id": "7200000000000002001",
            "identity_type": "BC_AUTH_TT",
            "display_name": "BC Spark Hà Nội",
            "identity_authorized_bc_id": "7100000000000001001",
        }
    )
    for advertiser_id in ("7200000000000002001", "7200000000000002003"):
        identities.append(
            {
                "identity_id": "IDSHARED0001",
                "advertiser_id": advertiser_id,
                "identity_type": "TT_USER",
                "display_name": "Shop dùng chung",
            }
        )
    members = [
        {"bc_id": "7100000000000001001", "email": "buyer.hn@example.com", "user_role": "ADMIN", "user_id": "8001"},
        {"bc_id": "7100000000000001001", "email": "buyer.hn@example.com", "user_role": "ADMIN", "user_id": "8001"},
        {"bc_id": "7100000000000001002", "email": "buyer.hn@example.com", "user_role": "ADMIN", "user_id": "8001"},
        {"bc_id": "7100000000000001002", "email": "media.hcm@example.com", "user_role": "STANDARD", "user_id": "8002"},
    ]
    reports = {
        "7200000000000002003": {"spend": 8500000, "prev_spend": 2100000, "cpa": 180000, "roas": 0.6, "conversion": 47},
        "7200000000000002001": {"spend": 1200000, "prev_spend": 1100000, "cpa": 45000, "roas": 3.2, "conversion": 26},
    }
    return {
        "tokens": {},
        "bcs": bcs,
        "advertisers": advertisers,
        "pixels": pixels,
        "identities": identities,
        "members": members,
        "assignments": [],
        "pixel_links": [{"pixel_id": item["pixel_id"], "advertiser_ids": [item["advertiser_id"]], "relation_status": "LINK"} for item in pixels]
        + [{"pixel_id": "7300000000000003999", "advertiser_ids": ["7200000000000002001", "7200000000000002003"], "relation_status": "LINK"}],
        "campaigns": [],
        "adgroups": [],
        "ads": [],
        "reports": reports,
        "emergency_paused": [],
        "fail_counts": {},
        "used_auth_codes": set(),
        "video_owners": {vid: {row["advertiser_id"] for row in advertisers} for vid in ("v", "vid-1", "demo-video")},
        "budget_calls": [],
        "status_calls": [],
        "campaign_budget_calls": [],
        "fail_ids": {},
        # QL-28: số lần bắn (7 ngày, 30 ngày) và chuyển đổi tùy chỉnh của Pixel Thời trang HN.
        "pixel_stats": {
            "7300000000000003001": {"COMPLETE_PAYMENT": (12, 40), "ADD_TO_CART": (0, 5), "ON_WEB_DETAIL": (0, 0)},
        },
        "custom_conversions": [
            {"custom_conversion_id": "CC_ACTIVE_1", "name": "Mua đơn > 500k", "event_source_id": "7300000000000003001", "optimization_event": "COMPLETE_PAYMENT", "activity_info": {"activity_status": "ACTIVE", "last_record_time": "2026-11-26 10:00:00"}},
            {"custom_conversion_id": "CC_QUIET_1", "name": "Thêm giỏ áo khoác", "event_source_id": "7300000000000003001", "optimization_event": "ADD_TO_CART", "activity_info": {"activity_status": "NO_RECENT_ACTIVITY", "last_record_time": "2026-10-01 10:00:00"}},
            {"custom_conversion_id": "CC_WAIT_1", "name": "Xem trang sale", "event_source_id": "7300000000000003001", "optimization_event": "ON_WEB_DETAIL", "activity_info": {"activity_status": "WAITING_FOR_ACTIVITY"}},
        ],
    }


STATE = _seed()


def reset() -> None:
    global STATE
    with _lock:
        STATE = _seed()


def _ok(data):
    return jsonify({"code": 0, "message": "OK", "request_id": uuid.uuid4().hex[:16], "data": data})


def _reject_adgroup_targeting(body: dict):
    """Cùng 40002 mà TikTok trả khi event, interest hoặc location không hợp."""
    event = str(body.get("optimization_event") or "")
    goal = str(body.get("optimization_goal") or "")
    objective = str(body.get("objective_type") or "")
    if event and not builder.optimization_event_required(objective or "TRAFFIC", goal or "CLICK", bool(body.get("pixel_id"))):
        return _err(f"optimization_event: one or more value of the param is not acceptable. value: {event}", 40002)
    if "interest_category_ids" in body and isinstance(body.get("interest_category_ids"), list) and not body.get("interest_category_ids"):
        return _err("interest_category_ids: Shorter than minimum length 1.", 40002)
    interests = body.get("interest_category_ids")
    if isinstance(interests, list):
        unknown = next((str(item) for item in interests if str(item) not in builder.mock_interest_ids()), "")
        if unknown:
            return _err(f"interest_category_ids: one or more value of the param is not acceptable. value: {unknown}", 40002)
    locations = body.get("location_ids")
    if isinstance(locations, list) and locations:
        allowed_locations = builder.mock_location_ids() | {
            str(row["location_id"]) for row in builder.FALLBACK_REGIONS if row.get("location_id")
        }
        unknown = next((str(item) for item in locations if str(item) not in allowed_locations), "")
        if unknown:
            return _err(f"location_ids: one or more value of the param is not acceptable. value: {unknown}", 40002)
    languages = body.get("languages")
    if isinstance(languages, list) and languages:
        allowed_languages = set(builder.LANGUAGES) | {"ms", "km", "fil", "fr", "de", "es", "pt", "ar", "ru"}
        bad = next((str(item) for item in languages if str(item) not in allowed_languages), "")
        if bad:
            return _err(f"languages: one or more value of the param is not acceptable. value: {bad}", 40002)
    gender = str(body.get("gender") or "")
    if gender and gender not in builder.GENDERS:
        return _err(f"gender: value is not acceptable. value: {gender}", 40002)
    ages = body.get("age_groups")
    if isinstance(ages, list) and ages:
        bad = next((str(item) for item in ages if str(item) not in builder.AGE_GROUPS), "")
        if bad:
            return _err(f"age_groups: one or more value of the param is not acceptable. value: {bad}", 40002)
    dayparting = str(body.get("dayparting") or "")
    if dayparting and (len(dayparting) != 336 or any(ch not in "01" for ch in dayparting)):
        return _err("dayparting phải là chuỗi 336 ký tự 0/1.", 40002)
    return None


def _page_args(default_size: int = 50):
    try:
        page = int(request.args.get("page") or 1)
        page_size = int(request.args.get("page_size") or default_size)
    except (TypeError, ValueError):
        return None
    if page < 1 or page_size < 1 or page_size > 50:
        return None
    return page, page_size


def _slice_page(rows: list, page: int, page_size: int) -> tuple[list, dict]:
    start = (page - 1) * page_size
    chunk = rows[start:start + page_size]
    total = len(rows)
    total_page = (total + page_size - 1) // page_size if total else 0
    return chunk, {"page": page, "page_size": page_size, "total_number": total, "total_page": total_page}


def _bc_payload(row: dict) -> dict:
    return {
        "bc_info": {
            "bc_id": row["bc_id"],
            "name": row["name"],
            "status": "ENABLE",
            "type": "AGENCY",
            "currency": "VND",
            "timezone": "Asia/Ho_Chi_Minh",
        },
        "user_role": "ADMIN",
        "ext_user_role": {"finance_role": "FINANCE_MANAGER"},
    }


def _err(message: str, code: int = 40002):
    return jsonify({"code": code, "message": message, "request_id": uuid.uuid4().hex[:16], "data": {}}), 200


def _collect_video_ids(value, found: list[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "video_id" and item:
                found.append(str(item))
            else:
                _collect_video_ids(item, found)
    elif isinstance(value, list):
        for item in value:
            _collect_video_ids(item, found)


def _foreign_video(body: dict, advertiser_id: str):
    found: list[str] = []
    _collect_video_ids(body, found)
    with _lock:
        owners = STATE.get("video_owners") or {}
        for video_id in found:
            owned = owners.get(video_id)
            if owned is not None and advertiser_id not in owned:
                return _err(f"Video {video_id} does not exist in advertiser {advertiser_id}", 40002)
    return None


def _auth_ok() -> bool:
    token = request.headers.get("Access-Token", "")
    with _lock:
        return token in STATE["tokens"]


def _seed_tt_accounts() -> list[dict]:
    """Tài khoản TikTok trong BC (asset TT_ACCOUNT) để thử «Liên kết tài khoản TikTok» với TKQC."""
    return [
        {"asset_id": "TTBC1001", "asset_name": "Kênh BC Hà Nội", "asset_type": "TT_ACCOUNT", "bc_id": "7100000000000001001"},
        {"asset_id": "TTBC1002", "asset_name": "Kênh BC HCM", "asset_type": "TT_ACCOUNT", "bc_id": "7100000000000001002"},
    ]


def create_mock_app() -> Flask:
    app = Flask("adflow_mock_tiktok")

    @app.get("/healthz")
    def health():
        return _ok({"status": "mock"})

    @app.get("/portal/auth")
    def portal():
        app_id = request.args.get("app_id", "")
        redirect = request.args.get("redirect_uri", "")
        state = request.args.get("state", "")
        auth_code = "mock-auth-" + uuid.uuid4().hex[:8]
        from html import escape as _esc

        html = f"""<!doctype html><html lang="vi"><head><meta charset="utf-8"><title>TikTok mock</title>
        <style>body{{font-family:sans-serif;background:#F3F4F6;display:flex;min-height:100vh;align-items:center;justify-content:center}}
        .c{{background:#fff;padding:32px;border-radius:12px;max-width:420px}}button{{background:#FE2C55;color:#fff;border:0;padding:10px 16px;border-radius:8px}}</style></head>
        <body><div class="c"><h2>Cho phép AdFlow Pro</h2><p>App ID: {_esc(app_id)}</p>
        <form method="get" action="{_esc(redirect)}"><input type="hidden" name="auth_code" value="{_esc(auth_code)}"><input type="hidden" name="state" value="{_esc(state)}">
        <button type="submit">Cho phép</button></form></div></body></html>"""
        return html

    @app.post("/open_api/v1.3/oauth2/access_token/")
    def access_token():
        body = request.get_json(force=True, silent=True) or {}
        if not body.get("app_id") or not body.get("secret") or not body.get("auth_code"):
            return _err("Thiếu app_id, secret hoặc auth_code", 40001)
        expected = env("MOCK_APP_SECRET")
        if expected:
            if body.get("secret") != expected:
                return _err("secret không khớp", 40101)
            code = str(body.get("auth_code") or "")
            with _lock:
                used = STATE.setdefault("used_auth_codes", set())
                if code in used:
                    return _err("auth_code đã dùng", 40110)
                used.add(code)
        token = "mock-token-" + uuid.uuid4().hex
        with _lock:
            STATE["tokens"][token] = body["app_id"]
            ids = [row["advertiser_id"] for row in STATE["advertisers"]]
        return _ok({"access_token": token, "advertiser_ids": ids, "scope": [1, 2, 4]})

    @app.post("/open_api/v1.3/oauth2/revoke_token/")
    def revoke_token():
        body = request.get_json(force=True, silent=True) or {}
        expected = env("MOCK_APP_SECRET")
        if expected and body.get("secret") != expected:
            return _err("secret không khớp", 40101)
        token = str(body.get("access_token") or "")
        if not token:
            return _err("Thiếu access_token", 40001)
        header = request.headers.get("Access-Token", "")
        if header and header != token:
            return _err("Access-Token không khớp", 40105)
        with _lock:
            STATE["tokens"].pop(token, None)
        return _ok({"app_id": str(body.get("app_id") or ""), "advertiser_ids": []})

    @app.before_request
    def guard():
        path = request.path
        if path.startswith("/open_api/") and "oauth2/access_token" not in path and "oauth2/revoke_token" not in path:
            if not _auth_ok():
                # 40105 là token hỏng. 40100 là giới hạn app, không dùng cho token sai.
                return _err("Access-Token không hợp lệ", 40105)

    @app.get("/open_api/v1.3/oauth2/advertiser/get/")
    def oauth_advertisers():
        with _lock:
            ids = [row["advertiser_id"] for row in STATE["advertisers"]]
        return _ok({"list": [{"advertiser_id": item, "advertiser_name": item} for item in ids]})

    @app.get("/open_api/v1.3/bc/get/")
    def bc_get():
        parsed = _page_args()
        if not parsed:
            return _err("page_size must be between 1 and 50", 40002)
        page, page_size = parsed
        with _lock:
            rows = [_bc_payload(row) for row in STATE["bcs"]]
        chunk, info = _slice_page(rows, page, page_size)
        return _ok({"list": chunk, "page_info": info})

    @app.get("/open_api/v1.3/bc/asset/get/")
    def bc_asset_get():
        bc_id = request.args.get("bc_id", "")
        asset_type = request.args.get("asset_type", "")
        if not bc_id or not asset_type:
            return _err("bc_id and asset_type are required", 40002)
        parsed = _page_args()
        if not parsed:
            return _err("page_size must be between 1 and 50", 40002)
        page, page_size = parsed
        with _lock:
            if asset_type == "PIXEL":
                rows = [row for row in STATE["pixels"] if row["bc_id"] == bc_id]
            elif asset_type == "ADVERTISER":
                rows = [
                    {
                        "asset_id": row["advertiser_id"],
                        "asset_name": row["name"],
                        "asset_type": "ADVERTISER",
                        "advertiser_role": "ADMIN",
                    }
                    for row in STATE["advertisers"]
                    if bc_id in (row.get("bc_ids") or [row.get("bc_id") or ""])
                ]
            elif asset_type == "TT_ACCOUNT":
                rows = [dict(row) for row in STATE.setdefault("bc_tt_accounts", _seed_tt_accounts()) if row["bc_id"] == bc_id]
            else:
                return _err("asset_type is invalid", 40002)
        chunk, info = _slice_page(rows, page, page_size)
        return _ok({"list": chunk, "page_info": info})

    @app.post("/open_api/v1.3/bc/asset/advertiser/assign/")
    def bc_tt_account_assign():
        body = request.get_json(force=True, silent=True) or {}
        bc_id, asset_id, adv = str(body.get("bc_id") or ""), str(body.get("asset_id") or ""), str(body.get("advertiser_id") or "")
        if not bc_id or not asset_id or not adv:
            return _err("bc_id, asset_id and advertiser_id are required", 40002)
        with _lock:
            tt = next((row for row in STATE.setdefault("bc_tt_accounts", _seed_tt_accounts()) if row["bc_id"] == bc_id and row["asset_id"] == asset_id), None)
            account = next((row for row in STATE["advertisers"] if row["advertiser_id"] == adv), None)
            if not tt or not account or bc_id not in (account.get("bc_ids") or [account.get("bc_id") or ""]):
                return _err("asset or advertiser not in this Business Center", 40001)
            STATE.setdefault("tt_assigns", []).append({"bc_id": bc_id, "asset_id": asset_id, "advertiser_id": adv})
            if not any(r["advertiser_id"] == adv and r["identity_id"] == asset_id for r in STATE["identities"]):
                STATE["identities"].append({"identity_id": asset_id, "advertiser_id": adv, "identity_type": "BC_AUTH_TT",
                                            "display_name": tt["asset_name"], "identity_authorized_bc_id": bc_id})
        return _ok({})

    @app.get("/open_api/v1.3/advertiser/info/")
    def advertiser_info():
        raw = request.args.get("advertiser_ids", "")
        if not raw:
            return _err("advertiser_ids is required", 40002)
        try:
            ids = json.loads(raw)
        except json.JSONDecodeError:
            return _err("advertiser_ids must be a JSON array", 40002)
        if not isinstance(ids, list):
            return _err("advertiser_ids must be a JSON array", 40002)
        if len(ids) > 100:
            return _err("advertiser_ids: maximum 100", 40002)
        wanted = {str(item) for item in ids}
        with _lock:
            rows = [row for row in STATE["advertisers"] if str(row["advertiser_id"]) in wanted]
        return _ok({"list": deepcopy(rows)})

    @app.get("/open_api/v1.3/pixel/list/")
    def pixel_list():
        advertiser_id = request.args.get("advertiser_id", "")
        with _lock:
            linked = {
                link["pixel_id"]
                for link in STATE["pixel_links"]
                if advertiser_id in link["advertiser_ids"] and link["relation_status"] == "LINK"
            }
            rows = [row for row in STATE["pixels"] if row["advertiser_id"] == advertiser_id or row["pixel_id"] in linked]
        try:
            page = int(request.args.get("page") or 1)
            size = int(request.args.get("page_size") or 20)
        except ValueError:
            return _err("page_size is invalid", 40002)
        if page < 1 or not 1 <= size <= 20:
            return _err("page_size must be between 1 and 20", 40002)
        wanted = request.args.get("filtering")
        if wanted:
            try:
                pid = str((json.loads(wanted) or {}).get("pixel_id") or "")
            except ValueError:
                return _err("filtering must be JSON", 40002)
            if pid:
                rows = [row for row in rows if str(row["pixel_id"]) == pid]
        total_page = max(1, (len(rows) + size - 1) // size)
        return _ok({"pixels": rows[(page - 1) * size : page * size], "page_info": {"page": page, "page_size": size, "total_number": len(rows), "total_page": total_page}})

    @app.get("/open_api/v1.3/pixel/event/stats/")
    def pixel_event_stats():
        """QL-28: số lần bắn xác định theo mã sự kiện. STATE['pixel_stats'][pixel_id][code] = (7 ngày, 30 ngày)."""
        if env("ADFLOW_MOCK_PIXEL_STATS_FAIL", "") == "1":
            return _err("Permission denied: Pixel read scope missing (mock)", 40001)
        try:
            ids = json.loads(request.args.get("pixel_ids") or "[]")
            rng = json.loads(request.args.get("date_range") or "{}")
        except ValueError:
            return _err("pixel_ids/date_range must be JSON", 40002)
        if not isinstance(ids, list) or not 1 <= len(ids) <= 10:
            return _err("pixel_ids accepts 1-10 ids", 40002)
        from datetime import date

        try:
            days = (date.fromisoformat(rng.get("end_date")) - date.fromisoformat(rng.get("start_date"))).days + 1
        except (TypeError, ValueError):
            return _err("date_range is invalid", 40002)
        if days > 30 or days < 1:
            return _err("date_range exceeds 30 days", 40002)
        out = []
        with _lock:
            for pid in ids:
                for code, (week, month) in (STATE.get("pixel_stats", {}).get(str(pid)) or {}).items():
                    out.append({"pixel_id": str(pid), "pixel_event_type": code, "total_count": week if days <= 7 else month})
        return _ok({"statistics": out})

    @app.get("/open_api/v1.3/file/music/get/")
    def music_get():
        scene = request.args.get("music_scene")
        if scene not in ("CAROUSEL_ADS", "CREATIVE_ASSET"):
            return _err("music_scene is required", 40002)
        search_type = request.args.get("search_type") or ""
        try:
            filtering = json.loads(request.args.get("filtering") or "{}")
        except ValueError:
            return _err("filtering is invalid", 40002)
        if scene == "CAROUSEL_ADS" and not search_type:
            return _err("Invalid param: 'search_type' is required for 'CAROUSEL_ADS'. Please check and try again.", 40002)
        if search_type == "SEARCH_BY_RECOMMEND" and not (2 <= len(filtering.get("image_urls") or []) <= 35):
            return _err("image_urls must contain 2-35 items", 40002)
        if search_type == "SEARCH_BY_KEYWORD" and not filtering.get("keyword"):
            return _err("keyword is required", 40002)
        with _lock:
            STATE.setdefault("music_calls", []).append({"search_type": search_type, "filtering": filtering})
        if env("ADFLOW_MOCK_MUSIC_EMPTY") == "1":
            return _ok({"musics": [], "page_info": {"page": 1, "page_size": 50, "total_number": 0, "total_page": 1}})
        musics = [
            {"music_id": "MUSIC_1", "file_name": "Nhạc vui 1", "duration": 30.0, "style": "Pop"},
            {"music_id": "MUSIC_2", "file_name": "Nhạc nhẹ 2", "duration": 25.0, "style": "Chill"},
        ]
        if search_type == "SEARCH_BY_RECOMMEND":
            musics = [{"music_id": "MUSIC_REC", "file_name": "Gợi ý", "duration": 20.0}] + musics
        return _ok({"musics": musics, "page_info": {"page": 1, "page_size": 50, "total_number": len(musics), "total_page": 1}})

    @app.get("/open_api/v1.3/custom_conversion/list/")
    def custom_conversion_list():
        if env("ADFLOW_MOCK_CC_FAIL", "") == "1":
            return _err("Permission denied: Custom Conversion scope missing (mock)", 40001)
        if request.args.get("event_source_type") != "PIXEL" or not request.args.get("event_source_id"):
            return _err("event_source_type and event_source_id are required", 40002)
        pid = str(request.args.get("event_source_id"))
        with _lock:
            rows = [dict(row) for row in STATE.get("custom_conversions", []) if str(row.get("event_source_id")) == pid]
        return _ok({"custom_conversions": rows, "page_info": {"page": 1, "page_size": 1000, "total_number": len(rows), "total_page": 1}})

    @app.get("/open_api/v1.3/identity/get/")
    def identity_get():
        advertiser_id = request.args.get("advertiser_id", "")
        kind = request.args.get("identity_type", "")
        bc = request.args.get("identity_authorized_bc_id", "")
        if kind == "BC_AUTH_TT" and not bc:
            return _err("identity_authorized_bc_id is required", 40002)
        with _lock:
            rows = [
                {key: value for key, value in row.items() if key != "advertiser_id"}
                for row in STATE["identities"]
                if row["advertiser_id"] == advertiser_id
                and (not kind or row.get("identity_type") == kind)
                and (not bc or str(row.get("identity_authorized_bc_id") or "") == bc)
            ]
        return _ok({"identity_list": rows})

    @app.post("/open_api/v1.3/identity/create/")
    def identity_create():
        body = request.get_json(force=True, silent=True) or {}
        row = {
            "identity_id": _new_id("ID"),
            "advertiser_id": str(body.get("advertiser_id")),
            "identity_type": body.get("identity_type") or "CUSTOMIZED_USER",
            "display_name": body.get("display_name") or "Brand",
        }
        with _lock:
            STATE["identities"].append(row)
        return _ok(row)

    @app.get("/open_api/v1.3/file/video/ad/info/")
    def video_info():
        advertiser_id = str(request.args.get("advertiser_id") or "")
        raw_ids = request.args.get("video_ids") or ""
        try:
            parsed_ids = json.loads(raw_ids) if raw_ids else []
        except json.JSONDecodeError:
            parsed_ids = []
        if env("ADFLOW_MOCK_FILE_READ_40010") == "1":
            return _err("The domain is not supported. use business-api.tiktok.com", 40010)
        if not isinstance(parsed_ids, list) or not parsed_ids:
            return _err("video_ids is required", 40002)
        video_id = str(parsed_ids[0])
        with _lock:
            owners = (STATE.get("video_owners") or {}).get(video_id)
        if not video_id or not owners:
            return _err(f"Video {video_id} does not exist", 40002)
        if advertiser_id not in owners:
            return _err(f"Video {video_id} does not exist in advertiser {advertiser_id}", 40002)
        return _ok({"list": [{"video_id": video_id, "video_cover_url": f"https://example.test/cover/{video_id}.jpg", "poster_url": f"https://example.test/poster/{video_id}.jpg"}]})

    @app.get("/open_api/v1.3/file/video/ad/search/")
    def video_search():
        raw = request.args.get("filtering") or "{}"
        try:
            filtering = json.loads(raw) if isinstance(raw, str) else {}
        except json.JSONDecodeError:
            filtering = {}
        if env("ADFLOW_MOCK_FILE_READ_40010") == "1":
            return _err("The domain is not supported. use business-api.tiktok.com", 40010)
        ids = filtering.get("video_ids") if isinstance(filtering, dict) else []
        if not isinstance(ids, list) or not ids:
            return _err("filtering.video_ids is required", 40002)
        video_id = str(ids[0])
        return _ok(
            {
                "list": [{"video_id": video_id, "video_cover_url": f"https://example.test/cover/{video_id}.jpg"}],
                "page_info": {"page": 1, "page_size": 1, "total_number": 1, "total_page": 1},
            }
        )

    @app.get("/open_api/v1.3/file/video/suggestcover/")
    def video_suggestcover():
        if env("ADFLOW_MOCK_FILE_READ_40010") == "1":
            return _err("The domain is not supported. use business-api.tiktok.com", 40010)
        video_id = str(request.args.get("video_id") or "")
        if not video_id:
            return _err("video_id is required", 40002)
        return _ok({"list": [{"id": f"frame-{video_id}", "url": f"https://example.test/frame/{video_id}.jpg", "width": 720, "height": 1280}]})

    @app.post("/open_api/v1.3/file/video/ad/upload/")
    def upload_video():
        body = request.form.to_dict() if request.form else (request.get_json(silent=True) or {})
        advertiser_id = str(body.get("advertiser_id") or "")
        if body.get("upload_type") == "UPLOAD_BY_VIDEO_ID":
            source = str(body.get("video_id") or "")
            with _lock:
                owners = (STATE.get("video_owners") or {}).get(source)
            if not source or not owners:
                return _err(f"Video {source} does not exist", 40002)
            new_id = _new_id("VID")
            with _lock:
                STATE["video_owners"][new_id] = {advertiser_id}
            return _ok([{"video_id": new_id}])
        new_id = _new_id("VID")
        with _lock:
            STATE["video_owners"].setdefault(new_id, set()).add(advertiser_id)
        return _ok([{"video_id": new_id}])

    @app.post("/open_api/v1.3/file/temporarily/upload/")
    def upload_temporary():
        if env("ADFLOW_MOCK_TEMP_UPLOAD_404") == "1":
            with _lock:
                STATE["temp_upload_404"] = int(STATE.get("temp_upload_404") or 0) + 1
            return Response("Not Found", status=404, mimetype="text/plain")
        body = request.form.to_dict() if request.form else (request.get_json(silent=True) or {})
        if body.get("upload_type") != "FILE" or body.get("content_type") not in ("image", "video", "music", "playable"):
            return _err("upload_type FILE and content_type are required", 40002)
        if not body.get("signature"):
            return _err("signature is required", 40002)
        return _ok({"file_id": _new_id("FILE"), "signature": body.get("signature")})

    @app.get("/open_api/v1.3/file/image/ad/info/")
    def image_info():
        try:
            ids = json.loads(request.args.get("image_ids") or "[]")
        except ValueError:
            return _err("image_ids is invalid", 40002)
        if not ids:
            return _err("image_ids is required", 40002)
        return _ok({"list": [{"image_id": str(i), "image_url": f"https://mock.tiktokcdn.test/img/{i}.jpg"} for i in ids]})

    @app.post("/open_api/v1.3/file/music/upload/")
    def upload_music():
        body = request.form.to_dict() if request.form else (request.get_json(silent=True) or {})
        if body.get("music_scene") not in ("CREATIVE_ASSET", "CAROUSEL_ADS", "CATALOG_CAROUSEL"):
            return _err("music_scene is invalid", 40002)
        if body.get("upload_type") != "UPLOAD_BY_FILE" or not body.get("music_signature"):
            return _err("music_signature is required", 40002)
        upload = request.files.get("music_file")
        if upload is None:
            return _err("music_file is required", 40002)
        data = upload.read()
        import hashlib as _hashlib

        if _hashlib.md5(data).hexdigest() != body.get("music_signature"):
            return _err("music_signature mismatch", 40002)
        STATE.setdefault("music_uploads", []).append({"advertiser_id": body.get("advertiser_id"), "file_name": body.get("file_name")})
        return _ok({"music_id": _new_id("UMUSIC"), "file_name": body.get("file_name"), "sources": ["USER"]})

    @app.post("/open_api/v1.3/file/image/ad/upload/")
    def upload_image():
        body = request.get_json(silent=True) or (request.form.to_dict() if request.form else {})
        if env("ADFLOW_MOCK_IMAGE_51004") == "1" and body.get("upload_type") != "UPLOAD_BY_FILE_ID":
            return _err("deprecated, use BindImagesToOwner", 51004)
        if body.get("upload_type") == "UPLOAD_BY_URL" and not body.get("image_url"):
            return _err("image_url is required", 40002)
        if body.get("upload_type") == "UPLOAD_BY_FILE_ID" and not body.get("file_id"):
            return _err("file_id is required", 40002)
        return _ok({"image_id": _new_id("IMG")})

    @app.get("/open_api/v1.3/tool/region/")
    def tool_region():
        if env("ADFLOW_MOCK_TOOL_404") == "1":
            return Response("not found", status=404)
        countries = [
            {
                "location_id": str(row["location_id"]),
                "name": row.get("name") or row.get("region_code") or "",
                "region_code": row.get("region_code") or "",
                "level": "COUNTRY",
                "parent_id": "",
            }
            for row in builder.FALLBACK_REGIONS
            if row.get("location_id")
        ]
        countries[1:1] = [
            {"location_id": "1581129", "name": "Hà Nội", "region_code": "VN", "level": "PROVINCE", "parent_id": "1562822"},
            {"location_id": "1580578", "name": "Thành phố Hồ Chí Minh", "region_code": "VN", "level": "PROVINCE", "parent_id": "1562822"},
        ]
        provinces = [
            {
                "location_id": row["id"],
                "name": row["name"],
                "region_code": "VN" if str(row["id"]).endswith("1") else "",
                "level": "PROVINCE",
                "parent_id": "1562822",
            }
            for row in builder.LOCATIONS
        ]
        return _ok({"region_info": provinces + countries})

    @app.get("/open_api/v1.3/tool/interest_category/")
    def tool_interest_category():
        if env("ADFLOW_MOCK_TOOL_404") == "1":
            return Response("not found", status=404)
        rows = list(builder.INTERESTS) + [
            {"id": "10002", "name": "Trang điểm", "parent_name": "Làm đẹp", "level": 2},
        ]
        return _ok({
            "interest_categories": [
                {
                    "interest_category_id": row["id"],
                    "interest_category_name": row["name"],
                    "parent_name": row.get("parent_name") or "",
                    "level": row.get("level") or "",
                }
                for row in rows
            ]
        })

    @app.get("/open_api/v1.3/tool/targeting/search/")
    def tool_targeting_search():
        if env("ADFLOW_MOCK_TOOL_404") == "1":
            return Response("not found", status=404)
        return _ok({"list": []})

    def _create(kind: str, smart: bool = False):
        body = request.get_json(force=True, silent=True) or {}
        if kind == "ad":
            # QL-28 B: luật định dạng ảnh của /ad/create/ (v1.3).
            for creative in body.get("creatives") or []:
                fmt = creative.get("ad_format")
                images = [str(x) for x in creative.get("image_ids") or [] if str(x)]
                if fmt == "CAROUSEL_ADS":
                    if not 1 <= len(images) <= 35:
                        return _err("CAROUSEL_ADS requires 1-35 image_ids", 40002)
                    if not creative.get("music_id") or creative.get("music_id") == "AUTO":
                        return _err("CAROUSEL_ADS requires music_id", 40002)
                    if creative.get("video_id"):
                        return _err("CAROUSEL_ADS does not accept video_id", 40002)
                    with _lock:
                        STATE.setdefault("carousel_creates", []).append({"advertiser_id": str(body.get("advertiser_id") or ""), "image_ids": images, "music_id": creative.get("music_id")})
                if fmt == "SINGLE_IMAGE" and len(images) != 1:
                    return _err("SINGLE_IMAGE requires exactly one image_id", 40002)
        if kind == "adgroup" and body.get("custom_conversion_id"):
            # QL-28: luật custom_conversion_id của /adgroup/create/ (v1.3).
            cc_id = str(body.get("custom_conversion_id"))
            with _lock:
                cc = next((row for row in STATE.get("custom_conversions", []) if str(row.get("custom_conversion_id")) == cc_id), None)
            if not body.get("pixel_id") or body.get("optimization_goal") != "CONVERT":
                return _err("custom_conversion_id requires pixel_id and optimization_goal CONVERT", 40002)
            if not cc or str(cc.get("event_source_id")) != str(body.get("pixel_id")):
                return _err("custom_conversion_id does not belong to pixel_id", 40002)
            if str(cc.get("optimization_event")) != str(body.get("optimization_event") or ""):
                return _err("optimization_event must equal the custom conversion's optimization_event", 40002)
            if (cc.get("activity_info") or {}).get("activity_status") not in ("ACTIVE", "NO_RECENT_ACTIVITY"):
                return _err("custom conversion is not active", 40002)
            with _lock:
                STATE.setdefault("cc_creates", []).append({"custom_conversion_id": cc_id, "advertiser_id": str(body.get("advertiser_id") or "")})
        name = str(body.get("campaign_name") or body.get("adgroup_name") or body.get("ad_name") or "")
        advertiser_id = str(body.get("advertiser_id") or "")
        raw_slow = (env("ADFLOW_MOCK_SLOW_SECONDS", "") or "").strip()
        try:
            slow = float(raw_slow) if raw_slow else 0.05
        except (TypeError, ValueError):
            note_number("ADFLOW_MOCK_SLOW_SECONDS", "Bỏ qua ADFLOW_MOCK_SLOW_SECONDS không hợp lệ, dùng 0.05.")
            slow = 0.05
        if slow < 0:
            note_number("ADFLOW_MOCK_SLOW_SECONDS", "Bỏ qua ADFLOW_MOCK_SLOW_SECONDS không hợp lệ, dùng 0.05.")
            slow = 0.05
        if "SLOWB" in name:
            time.sleep(slow)
        key = {"campaign": "campaign_id", "adgroup": "adgroup_id", "ad": "ad_id"}[kind]
        bucket = {"campaign": "campaigns", "adgroup": "adgroups", "ad": "ads"}[kind]
        request_id = str(body.get("request_id") or "")
        if request_id and env("ADFLOW_MOCK_DEDUPE", "1") != "0":
            ttl = _request_ttl()
            now = time.time()
            with _lock:
                for row in STATE[bucket]:
                    if str(row.get("request_id") or "") != request_id:
                        continue
                    seen = float(row.get("_request_seen") or 0)
                    if ttl >= 0 and now - seen > ttl:
                        continue
                    found = row[key]
                    if kind == "ad":
                        return _ok({"ad_ids": [found], "ad_id": found})
                    return _ok({key: found})
        if builder.name_weight(name) > 512:
            return _err("Tên vượt 512", 40002)
        err_match = re.search(r"ERR(\d)", name)
        if kind == "campaign" and err_match and advertiser_id.endswith("2001"):
            with _lock:
                token = ("ERR", name, advertiser_id)
                count = STATE["fail_counts"].get(token, 0)
                STATE["fail_counts"][token] = count + 1
            if count < int(err_match.group(1)):
                return _err("proxy injected error", 40002)
        plain = re.sub(r" #[0-9a-f]{8}$", "", name)
        if "QPS" in plain:
            with _lock:
                token = ("QPS", request_id or plain)
                count = STATE["fail_counts"].get(token, 0)
                STATE["fail_counts"][token] = count + 1
            if count == 0:
                return _err("App reaches the QPS limit 1, current QPS is 2.", 40100)
        if "FAIL" in plain:
            with _lock:
                token = ("FAIL", plain)
                STATE["fail_counts"][token] = STATE["fail_counts"].get(token, 0) + 1
                attempt = STATE["fail_counts"][token]
            if attempt == 1:
                return _err("Mock từ chối tên chứa FAIL", 40002)
        for required in {
            "campaign": ["advertiser_id", "campaign_name", "objective_type"],
            "adgroup": ["advertiser_id", "campaign_id", "adgroup_name"],
            "ad": ["advertiser_id", "adgroup_id"],
        }[kind]:
            if not body.get(required):
                return _err(f"Thiếu {required}", 40001)
        if kind == "campaign" and body.get("catalog_id"):
            return _err("catalog_id is not a field of campaign/create", 40002)
        if kind == "campaign" and smart:
            # /smart_plus/campaign/create/: không có virtual_objective_type.
            # WEB_CONVERSIONS bắt buộc sales_destination. Không đọc builder.
            if body.get("virtual_objective_type"):
                return _err("virtual_objective_type is not supported", 40002)
            if str(body.get("objective_type") or "") == "WEB_CONVERSIONS" and body.get("sales_destination") in (None, ""):
                return _err("sales_destination is required", 40002)
        elif kind == "campaign":
            # /campaign/create/ v1.3: sales_destination chỉ hợp lệ khi virtual_objective_type = SALES.
            destination = body.get("sales_destination")
            virtual = str(body.get("virtual_objective_type") or "")
            objective = str(body.get("objective_type") or "")
            if destination not in (None, "") and virtual != "SALES":
                return _err("Sales destination not supported", 40002)
            if virtual and virtual != "SALES":
                return _err("virtual_objective_type is not supported", 40002)
            if virtual == "SALES" and objective not in ("WEB_CONVERSIONS", "PRODUCT_SALES"):
                return _err("virtual_objective_type is not supported", 40002)
            # Tài liệu create-a-campaign v1.3: bật CBO thì chỉ nhận TOTAL / DYNAMIC_DAILY_BUDGET cho các mục tiêu này
            # (lỗi thật 29/11 trên máy khách: «Budget mode is invalid.»). Mock không đọc builder.
            if (
                body.get("budget_optimize_on")
                and str(body.get("budget_mode") or "") == "BUDGET_MODE_DAY"
                and objective in ("TRAFFIC", "APP_PROMOTION", "WEB_CONVERSIONS", "LEAD_GENERATION", "PRODUCT_SALES")
            ):
                return _err("Budget mode is invalid.", 40002)
        if kind == "adgroup" and "catalog_id" in body and not str(body.get("catalog_id") or "").strip():
            return _err("catalog_id is required", 40002)
        if kind == "adgroup":
            rejected = _reject_adgroup_targeting(body)
            if rejected:
                return rejected
        if kind == "ad":
            creatives = body.get("creatives") or []
            first_cta = creatives[0] if creatives and isinstance(creatives[0], dict) else {}
            cta = str(first_cta.get("call_to_action") or body.get("call_to_action") or "")
            if cta and cta not in builder.CTA_VALUES:
                return _err(f"call_to_action: value is not acceptable. value: {cta}", 40002)
            if "page_id" in first_cta and not str(first_cta.get("page_id") or "").strip():
                return _err("page_id is required", 40002)
            creatives = body.get("creatives") or []
            first = creatives[0] if creatives and isinstance(creatives[0], dict) else {}
            fmt = str(first.get("ad_format") or body.get("ad_format") or "")
            images = first.get("image_ids") or body.get("image_ids") or []
            if fmt == "SINGLE_VIDEO" and not [item for item in images if str(item).strip()]:
                if env("ADFLOW_MOCK_AD_BINDING_51004") == "1":
                    return _err("Service error: error_code=1601 CheckMaterialBinding AUTHORIZATION_DENY", 51004)
                return _err("image_ids: Missing required field for SINGLE_VIDEO.", 40002)
            denied = _foreign_video(body, advertiser_id)
            if denied:
                return denied
        new_id = _new_id(kind[:3].upper())
        if env("ADFLOW_MOCK_CREATE_TIME", "string") == "epoch":
            created_at = time.time()
        else:
            created_at = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
        record = {key: new_id, "create_time": created_at, "_request_seen": time.time(), **body}
        if smart:
            record["campaign_automation_type"] = "UPGRADED_SMART_PLUS"
            record["smart_plus"] = True
        with _lock:
            STATE[bucket].append(record)
        if "SLOWA" in name:
            time.sleep(slow)
        if "TMO" in name:
            return Response("Gateway Timeout", status=504, mimetype="text/plain")
        if "E500" in name:
            return Response("Internal Server Error", status=500, mimetype="text/plain")
        if kind == "adgroup" and not str(record.get("budget_mode") or "").strip():
            record["budget_mode"] = "BUDGET_MODE_TOTAL"
        if kind == "adgroup" and str(record.get("budget_mode") or "") in {"BUDGET_MODE_DAY", "BUDGET_MODE_DYNAMIC_DAILY_BUDGET", "BUDGET_MODE_DYNAMIC_DAILY"}:
            with _lock:
                for row in STATE["adgroups"]:
                    if str(row.get("adgroup_id")) == new_id and not row.get("scheduled_budget"):
                        row["scheduled_budget"] = 0.0
        if kind == "ad":
            return _ok({"ad_ids": [new_id], "ad_id": new_id})
        return _ok({key: new_id})

    def _page(rows: list[dict]):
        try:
            page = int(request.args.get("page") or 1)
            size = int(request.args.get("page_size") or 100)
        except (TypeError, ValueError):
            return _err("page_size không hợp lệ", 40002)
        if page < 1 or size < 1 or size > 1000:
            return _err("page_size must be between 1 and 1000", 40002)
        start = (page - 1) * size
        total_page = max(1, (len(rows) + size - 1) // size) if rows else 0
        return _ok({"list": rows[start : start + size], "page_info": {"page": page, "page_size": size, "total_page": total_page, "total_number": len(rows)}})

    _known_fields = {
        "campaign": {"campaign_id", "campaign_name", "operation_status", "secondary_status", "budget", "budget_mode",
                     "budget_optimize_on", "campaign_automation_type", "is_smart_performance_campaign", "objective_type",
                     "modify_time", "create_time", "advertiser_id", "objective"},
        "adgroup": {"adgroup_id", "adgroup_name", "campaign_id", "campaign_name", "operation_status", "secondary_status",
                    "budget", "budget_mode", "modify_time", "create_time", "advertiser_id", "optimization_goal"},
    }

    def _listed(kind: str, bucket: str):
        fault = env("ADFLOW_MOCK_GET_FAULT", "")
        if fault in (kind, "all"):
            return Response("reconcile down", status=500, mimetype="text/plain")
        advertiser_id = request.args.get("advertiser_id", "")
        # QL-31: mô phỏng TK chậm / lỗi để kiểm job đọc song song và hạn từng TK.
        slow = {item.strip() for item in env("ADFLOW_MOCK_SLOW_ADV", "").split(",") if item.strip()}
        latency = env("ADFLOW_MOCK_LATENCY_MS", "")
        try:
            delay = max(0.0, float(latency) / 1000.0) if latency else 0.0
        except ValueError:
            delay = 0.0
        if advertiser_id in slow:
            delay = max(delay, float(env("ADFLOW_MOCK_SLOW_ADV_SECONDS", "3") or 3))
        if delay:
            time.sleep(min(delay, 60.0))
        failing = {item.strip() for item in env("ADFLOW_MOCK_FAIL_ADV", "").split(",") if item.strip()}
        if advertiser_id in failing:
            return _err("Advertiser is not authorized (mock)", 40001)
        raw_fields = request.args.get("fields")
        if raw_fields is not None and kind in _known_fields:
            try:
                wanted = json.loads(raw_fields)
            except ValueError:
                return _err("fields must be a JSON array", 40002)
            if not isinstance(wanted, list) or not all(isinstance(item, str) for item in wanted):
                return _err("fields must be a JSON array of strings", 40002)
            unknown = [item for item in wanted if item not in _known_fields[kind]]
            if unknown:
                return _err(f"Invalid fields: {unknown}", 40002)
        with _lock:
            rows = [row for row in STATE[bucket] if str(row.get("advertiser_id")) == str(advertiser_id)]
        return _page(rows)

    @app.get("/open_api/v1.3/campaign/get/")
    def campaign_get():
        return _listed("campaign", "campaigns")

    @app.get("/open_api/v1.3/ad/get/")
    def ad_get():
        return _listed("ad", "ads")

    @app.get("/open_api/v1.3/adgroup/get/")
    def adgroup_get():
        return _listed("adgroup", "adgroups")

    @app.get("/open_api/v1.3/smart_plus/campaign/get/")
    def smart_campaign_get():
        return _listed("campaign", "campaigns")

    @app.get("/open_api/v1.3/smart_plus/adgroup/get/")
    def smart_adgroup_get():
        return _listed("adgroup", "adgroups")

    @app.get("/open_api/v1.3/smart_plus/ad/get/")
    def smart_ad_get():
        return _listed("ad", "ads")

    app.add_url_rule("/open_api/v1.3/campaign/create/", "c_create", lambda: _create("campaign"), methods=["POST"])
    app.add_url_rule("/open_api/v1.3/adgroup/create/", "g_create", lambda: _create("adgroup"), methods=["POST"])
    app.add_url_rule("/open_api/v1.3/ad/create/", "a_create", lambda: _create("ad"), methods=["POST"])
    def gmv_create():
        body = request.get_json(force=True, silent=True) or {}
        if body.get("shopping_ads_type") not in ("PRODUCT", "LIVE"):
            return _err("shopping_ads_type không hợp lệ")
        if not body.get("advertiser_id") or not body.get("campaign_name"):
            return _err("Thiếu advertiser_id hoặc campaign_name", 40001)
        if float(body.get("roas_bid") or 0) <= 0:
            return _err("roas_bid phải lớn hơn 0", 40002)
        if body.get("deep_bid_type") not in (None, "", "VO_MIN_ROAS"):
            return _err("deep_bid_type phải là VO_MIN_ROAS", 40002)
        if body.get("shopping_ads_type") == "LIVE" and not (body.get("identity_list") or body.get("identity_id")):
            return _err("LIVE cần identity_id", 40002)
        specific = body.get("product_specific_type")
        if body.get("shopping_ads_type") == "LIVE" and specific not in (None, ""):
            return _err("product_specific_type chỉ hợp lệ khi shopping_ads_type là PRODUCT", 40002)
        if body.get("shopping_ads_type") == "PRODUCT" and specific not in (None, "", "ALL"):
            return _err("product_specific_type chỉ nhận ALL khi không có item_group_ids", 40002)
        new_id = _new_id("GMV")
        record = {"campaign_id": new_id, "objective_type": "GMV_MAX", **body}
        with _lock:
            STATE["campaigns"].append(record)
        return _ok({"campaign_id": new_id})

    app.add_url_rule("/open_api/v1.3/campaign/gmv_max/create/", "gmv_new", gmv_create, methods=["POST"])
    app.add_url_rule("/open_api/v1.3/gmv_max/campaign/create/", "gmv_old", gmv_create, methods=["POST"])

    @app.post("/open_api/v1.3/rf/inventory/estimate/")
    def rf_estimate():
        body = request.get_json(force=True, silent=True) or {}
        if body.get("objective_type") != "RF_REACH":
            return _err("objective_type phải là RF_REACH")
        budget = float(body.get("budget") or 0)
        return _ok({"budget": budget, "purchased_impression": 10, "purchased_reach": 4, "cpm": 15000})

    @app.post("/open_api/v1.3/adgroup/rf/create/")
    def rf_adgroup():
        body = request.get_json(force=True, silent=True) or {}
        for key in ("advertiser_id", "campaign_id", "schedule_end_time", "frequency", "purchased_impression", "purchased_reach"):
            if not body.get(key):
                return _err(f"Thiếu {key}", 40001)
        new_id = _new_id("RFG")
        with _lock:
            STATE["adgroups"].append({"adgroup_id": new_id, **body})
        return _ok({"adgroup_id": new_id})

    app.add_url_rule("/open_api/v1.3/smart_plus/campaign/create/", "sc", lambda: _create("campaign", True), methods=["POST"])
    app.add_url_rule("/open_api/v1.3/smart_plus/adgroup/create/", "sg", lambda: _create("adgroup", True), methods=["POST"])
    app.add_url_rule("/open_api/v1.3/smart_plus/ad/create/", "sa", lambda: _create("ad", True), methods=["POST"])

    def _set_status(bucket: str, id_key: str, ids: list, status: str, advertiser_id: str) -> None:
        with _lock:
            for row in STATE[bucket]:
                if "ALL" in ids or row.get(id_key) in ids:
                    if "ALL" in ids and str(row.get("advertiser_id")) != str(advertiser_id):
                        continue
                    row["operation_status"] = status

    def _status_write(bucket: str, id_key: str, path: str):
        body = request.get_json(force=True, silent=True) or {}
        status = str(body.get("operation_status") or "")
        advertiser_id = str(body.get("advertiser_id") or "")
        raw_ids = body.get(id_key + "s") or body.get("campaign_ids") or body.get("adgroup_ids") or []
        if not isinstance(raw_ids, list):
            raw_ids = []
        if "ALL" in raw_ids:
            _set_status(bucket, id_key, raw_ids, status, advertiser_id)
            with _lock:
                STATE["emergency_paused"].append(advertiser_id)
                STATE.setdefault("status_calls", []).append({"path": path, "advertiser_id": advertiser_id, "ids": ["ALL"], "status": status})
            return _ok({"status": status})
        ids = [str(item) for item in raw_ids if str(item)]
        if len(ids) < 1 or len(ids) > 20:
            return _err("campaign_ids/adgroup_ids phải từ 1 đến 20", 40002)
        failed, ambiguous, errors, applied = _split_failures(ids)
        with _lock:
            partial = STATE.get("status_partial")
        if isinstance(partial, list):
            applied = [item for item in ids if item in {str(one) for one in partial}]
            failed = [item for item in ids if item not in applied]
        _set_status(bucket, id_key, applied, status, advertiser_id)
        with _lock:
            STATE.setdefault("status_calls", []).append({"path": path, "advertiser_id": advertiser_id, "ids": ids, "status": status, "applied": applied})
        if id_key == "campaign_id":
            data = {"campaign_ids": applied, "campaign_list": [{"campaign_id": item, "status": status} for item in applied]}
        else:
            data = {
                "adgroup_ids": applied,
                "error_list": [{"adgroup_id": item, "error_message": errors.get(item, "")} for item in failed + ambiguous],
            }
        if isinstance(partial, list):
            return jsonify({"code": 20001, "message": "Partially successful", "request_id": "partial-20001", "data": data})
        return _ok(data)

    @app.post("/open_api/v1.3/campaign/status/update/")
    def status_update():
        return _status_write("campaigns", "campaign_id", "/campaign/status/update/")

    @app.post("/open_api/v1.3/adgroup/status/update/")
    def adgroup_status_update():
        return _status_write("adgroups", "adgroup_id", "/adgroup/status/update/")

    @app.post("/open_api/v1.3/ad/status/update/")
    def ad_status_update():
        body = request.get_json(force=True, silent=True) or {}
        ids = [str(item) for item in (body.get("ad_ids") or []) if str(item)]
        _set_status("ads", "ad_id", ids, body.get("operation_status"), str(body.get("advertiser_id") or ""))
        return _ok({"ad_ids": ids})

    @app.post("/open_api/v1.3/smart_plus/campaign/status/update/")
    def smart_campaign_status():
        return _status_write("campaigns", "campaign_id", "/smart_plus/campaign/status/update/")

    @app.post("/open_api/v1.3/smart_plus/adgroup/status/update/")
    def smart_adgroup_status():
        return _status_write("adgroups", "adgroup_id", "/smart_plus/adgroup/status/update/")

    @app.post("/open_api/v1.3/smart_plus/ad/status/update/")
    def smart_ad_status():
        body = request.get_json(force=True, silent=True) or {}
        ids = [str(item) for item in (body.get("smart_plus_ad_ids") or body.get("ad_ids") or []) if str(item)]
        _set_status("ads", "ad_id", ids, body.get("operation_status"), str(body.get("advertiser_id") or ""))
        return _ok({"ad_ids": ids})

    @app.post("/open_api/v1.3/adgroup/budget/update/")
    def budget_update():
        body = request.get_json(force=True, silent=True) or {}
        budget_rows = body.get("budget")
        scheduled_rows = body.get("scheduled_budget")
        has_budget = isinstance(budget_rows, list) and len(budget_rows) > 0
        has_scheduled = isinstance(scheduled_rows, list) and len(scheduled_rows) > 0
        if has_budget == has_scheduled:
            return _err("Chỉ một trong hai mảng budget hoặc scheduled_budget", 40002)
        field = "budget" if has_budget else "scheduled_budget"
        rows = budget_rows if has_budget else scheduled_rows
        if len(rows) > 20:
            return _err("Tối đa 20 id", 40002)
        parsed = []
        for row in rows:
            if not isinstance(row, dict):
                return _err("budget không phải số", 40002)
            try:
                amount = float(row.get(field))
            except (TypeError, ValueError):
                return _err("budget không phải số", 40002)
            if amount != amount or amount in (float("inf"), float("-inf")) or amount <= 0:
                return _err("budget phải lớn hơn 0", 40002)
            parsed.append({"adgroup_id": str(row.get("adgroup_id") or ""), field: amount})
        daily_modes = {"BUDGET_MODE_DAY", "BUDGET_MODE_DYNAMIC_DAILY_BUDGET", "BUDGET_MODE_DYNAMIC_DAILY"}
        with _lock:
            modes = {str(group.get("adgroup_id")): str(group.get("budget_mode") or "BUDGET_MODE_TOTAL") for group in STATE["adgroups"]}
        for row in parsed:
            mode = modes.get(row["adgroup_id"], "BUDGET_MODE_TOTAL")
            if mode == "BUDGET_MODE_INFINITE":
                return _err("Không sửa ngân sách không giới hạn", 40002)
            if mode in daily_modes and field != "scheduled_budget":
                return _err("Dùng scheduled_budget cho ngân sách ngày", 40002)
            if mode not in daily_modes and field != "budget":
                return _err("Dùng budget cho ngân sách trọn đời", 40002)
        failed, ambiguous, errors, applied_ids = _split_failures([row["adgroup_id"] for row in parsed])
        cleaned = [row for row in parsed if row["adgroup_id"] in applied_ids]
        with _lock:
            STATE.setdefault("budget_calls", []).append(cleaned)
            for row in cleaned:
                for group in STATE["adgroups"]:
                    if str(group.get("adgroup_id")) == row["adgroup_id"]:
                        if field == "budget":
                            group["budget"] = row["budget"]
                        else:
                            group["scheduled_budget"] = row["scheduled_budget"]
        return _ok({"updated": cleaned})

    @app.post("/open_api/v1.3/campaign/update/")
    def campaign_update():
        body = request.get_json(force=True, silent=True) or {}
        campaign_id = str(body.get("campaign_id") or "")
        try:
            amount = float(body.get("budget"))
        except (TypeError, ValueError):
            return _err("budget không phải số", 40002)
        if amount != amount or amount in (float("inf"), float("-inf")) or amount <= 0:
            return _err("budget phải lớn hơn 0", 40002)
        failed, ambiguous, errors, applied = _split_failures([campaign_id])
        with _lock:
            STATE.setdefault("campaign_budget_calls", []).append(
                {"advertiser_id": str(body.get("advertiser_id") or ""), "campaign_id": campaign_id, "budget": amount, "applied": campaign_id in applied}
            )
            if campaign_id in applied:
                for row in STATE["campaigns"]:
                    if str(row.get("campaign_id")) == campaign_id:
                        row["budget"] = amount
        return _ok({"campaign_id": campaign_id})

    _REPORT_LEVELS = {
        "AUCTION_ADVERTISER": ("advertiser_id", None),
        "AUCTION_CAMPAIGN": ("campaign_id", "campaigns"),
        "AUCTION_ADGROUP": ("adgroup_id", "adgroups"),
        "AUCTION_AD": ("ad_id", "ads"),
    }

    def _json_arg(name, default=None):
        raw = request.args.get(name)
        if raw is None:
            return default
        try:
            return json.loads(raw)
        except ValueError:
            return "__bad__"

    @app.get("/open_api/v1.3/report/integrated/get/")
    def report():
        """QL-29: kiểm tham số như TikTok thật (đóng lỗ «mock nhận mọi thứ» đã che lỗi RC)."""
        from datetime import date

        level = request.args.get("data_level") or ""
        if level not in _REPORT_LEVELS:
            return _err("data_level is invalid", 40002)
        if (request.args.get("report_type") or "") != "BASIC":
            return _err("report_type is required", 40002)
        lifetime = str(request.args.get("query_lifetime") or "").lower() == "true"
        start_raw, end_raw = request.args.get("start_date"), request.args.get("end_date")
        if not lifetime and (not start_raw or not end_raw):
            return _err("start_date and end_date are required when query_lifetime is false", 40002)
        dims = _json_arg("dimensions", [])
        metrics_wanted = _json_arg("metrics", [])
        if dims == "__bad__" or metrics_wanted == "__bad__" or not isinstance(dims, list) or not isinstance(metrics_wanted, list):
            return _err("dimensions/metrics must be JSON arrays", 40002)
        key, bucket = _REPORT_LEVELS[level]
        if key not in dims or any(item not in (key, "stat_time_day") for item in dims):
            return _err(f"dimensions {dims} do not match data_level {level}", 40002)
        days = 1
        if not lifetime:
            try:
                start_d, end_d = date.fromisoformat(start_raw), date.fromisoformat(end_raw)
            except ValueError:
                return _err("date format must be YYYY-MM-DD", 40002)
            if end_d < start_d:
                return _err("end_date must be after start_date", 40002)
            days = (end_d - start_d).days + 1
            limit = 30 if "stat_time_day" in dims else 365
            if days > limit:
                return _err(f"date range exceeds {limit} days", 40002)
        many = _json_arg("advertiser_ids", None)
        if many == "__bad__":
            return _err("advertiser_ids must be a JSON array", 40002)
        if many is not None:
            if not isinstance(many, list) or not 1 <= len(many) <= 5:
                return _err("advertiser_ids accepts 1-5 ids", 40002)
            ids = [str(item) for item in many]
        else:
            ids = [str(request.args.get("advertiser_id") or "")]
        try:
            page = int(request.args.get("page") or 1)
            size = int(request.args.get("page_size") or 10)
        except ValueError:
            return _err("page_size is invalid", 40002)
        if page < 1 or not 1 <= size <= 1000:
            return _err("page_size must be between 1 and 1000", 40002)
        failing = {item.strip() for item in env("ADFLOW_MOCK_REPORT_FAIL_ADV", "").split(",") if item.strip()}
        if failing & set(ids):
            return _err("No permission to access advertiser report (mock)", 40001)
        if level == "AUCTION_ADVERTISER":
            advertiser_id = ids[0]
            with _lock:
                metrics = STATE["reports"].get(
                    advertiser_id,
                    {"spend": 300000, "prev_spend": 280000, "cpa": 50000, "roas": 2.4, "conversion": 6},
                )
            with _lock:
                STATE.setdefault("report_calls", []).append({"level": level, "ids": ids, "start": start_raw, "end": end_raw})
            return _ok(
                {
                    "list": [
                        {
                            "dimensions": {"advertiser_id": advertiser_id},
                            "metrics": {
                                "spend": metrics["spend"],
                                "prev_spend": metrics["prev_spend"],
                                "cpa": metrics["cpa"],
                                "complete_payment_roas": metrics["roas"],
                                "conversion": metrics["conversion"],
                            },
                        }
                    ],
                    "page_info": {"page": 1, "page_size": size, "total_page": 1, "total_number": 1},
                }
            )
        with _lock:
            currency = {str(row["advertiser_id"]): row.get("currency") or "VND" for row in STATE["advertisers"]}
            objects = [dict(row) for row in STATE[bucket] if str(row.get("advertiser_id")) in ids]
            STATE.setdefault("report_calls", []).append({"level": level, "ids": ids, "start": start_raw, "end": end_raw})
        rows = []
        for obj in objects:
            object_id = str(obj.get(key) or "")
            if not object_id:
                continue
            seed = sum(ord(ch) for ch in object_id) % 97 + 3
            cur = currency.get(str(obj.get("advertiser_id")), "VND")
            unit = 1000 if cur == "VND" else 0.05
            impressions = seed * 100 * days
            clicks = seed * 3 * days
            spend = round(seed * 50 * unit * days, 2)
            conversions = (seed % 5) * days
            metric_values = {
                "spend": f"{spend:.2f}",
                "impressions": str(impressions),
                "clicks": str(clicks),
                "ctr": f"{clicks / impressions * 100:.2f}",
                "cpc": f"{spend / clicks:.2f}",
                "cpm": f"{spend / impressions * 1000:.2f}",
                "reach": str(int(impressions * 0.6)),
                "frequency": "1.67",
                "conversion": str(conversions),
                "cost_per_conversion": f"{spend / conversions:.2f}" if conversions else "0.00",
                "conversion_rate": f"{conversions / clicks * 100:.2f}" if clicks else "0.00",
                "complete_payment_roas": "-" if seed % 3 == 0 else f"{(seed % 7) / 2:.2f}",
                "video_play_actions": str(impressions // 2),
                "video_watched_2s": str(impressions // 3),
                "video_watched_6s": str(impressions // 5),
                "campaign_name": obj.get("campaign_name") or "",
                "adgroup_name": obj.get("adgroup_name") or "",
                "ad_name": obj.get("ad_name") or "",
            }
            picked = {name: metric_values.get(name, "-") for name in metrics_wanted}
            if many is not None:
                picked["currency"] = cur
                picked["advertiser_id"] = str(obj.get("advertiser_id"))
            rows.append({"dimensions": {key: object_id}, "metrics": picked})
        rows.sort(key=lambda item: item["dimensions"][key])
        total_page = max(1, (len(rows) + size - 1) // size)
        chunk = rows[(page - 1) * size : page * size]
        return _ok({"list": chunk, "page_info": {"page": page, "page_size": size, "total_page": total_page, "total_number": len(rows)}})

    @app.post("/open_api/v1.3/bc/member/invite/")
    def member_invite():
        body = request.get_json(force=True, silent=True) or {}
        bc_id = str(body.get("bc_id") or "")
        emails = body.get("emails") or ([body["email"]] if body.get("email") else [])
        role = body.get("user_role") or "STANDARD"
        created = []
        with _lock:
            for email in emails:
                row = {"bc_id": bc_id, "email": email, "user_role": role, "user_id": _new_id("U")}
                STATE["members"].append(row)
                created.append(row)
        return _ok({"list": created})

    @app.get("/open_api/v1.3/bc/member/get/")
    def member_get():
        bc_id = request.args.get("bc_id", "")
        if not bc_id:
            return _err("bc_id is required", 40002)
        with _lock:
            rows = []
            for row in STATE["members"]:
                if row["bc_id"] != bc_id:
                    continue
                item = dict(row)
                item["user_email"] = row.get("user_email") or row.get("email") or ""
                rows.append(item)
        return _ok({"list": rows, "page_info": {"page": 1, "page_size": 50, "total_number": len(rows), "total_page": 1 if rows else 0}})

    @app.post("/open_api/v1.3/bc/asset/assign/")
    def asset_assign():
        body = request.get_json(force=True, silent=True) or {}
        row = {
            "bc_id": str(body.get("bc_id")),
            "user_id": str(body.get("user_id") or ""),
            "asset_type": body.get("asset_type") or "ADVERTISER",
            "asset_id": str(body.get("asset_id") or body.get("advertiser_id") or ""),
            "advertiser_role": body.get("advertiser_role") or "OPERATOR",
        }
        if not row["bc_id"] or not row["asset_id"]:
            return _err("Thiếu bc_id hoặc asset_id")
        if row["asset_type"] not in ("ADVERTISER", "CATALOG", "TIKTOK_SHOP", "LEAD", "TT_ACCOUNT", "MANAGED_BUSINESS_ACCOUNT"):
            return _err("asset_type is invalid", 40002)
        if row["asset_type"] == "TT_ACCOUNT":
            roles = body.get("tt_account_roles") or []
            if not roles or "PUBLISH_VIDEO_ADS_ONLY" in roles and "PUBLISH_VIDEO_SHOW_ON_TT_PROFILE_AND_ADS" in roles:
                return _err("tt_account_roles is invalid", 40002)
            row["tt_account_roles"] = list(roles)
            row.pop("advertiser_role")
        with _lock:
            STATE["assignments"].append(row)
        return _ok(row)

    @app.get("/open_api/v1.3/bc/asset/member/get/")
    def asset_member_get():
        asset_id = request.args.get("asset_id", "")
        with _lock:
            rows = [row for row in STATE["assignments"] if row["asset_id"] == asset_id]
        return _ok({"list": rows})

    @app.post("/open_api/v1.3/bc/pixel/link/update/")
    def pixel_link():
        body = request.get_json(force=True, silent=True) or {}
        code = str(body.get("pixel_code") or "")
        advertiser_ids = [str(item) for item in body.get("advertiser_ids") or []]
        relation = body.get("relation_status") or "LINK"
        # TikTok thật: bắt buộc pixel_code (mã chữ), không nhận pixel_id.
        if not code or not advertiser_ids or not body.get("bc_id"):
            return _err("pixel_code: Missing data for required field.", 40002)
        with _lock:
            pixel = next((row for row in STATE["pixels"] if str(row.get("pixel_code")) == code), None)
            if pixel is None:
                return _err("Pixel not found", 40002)
            pixel_id = str(pixel.get("pixel_id"))
            owner = (pixel or {}).get("bc_id") or ""
            owners = {str(row["advertiser_id"]): row.get("bc_id") for row in STATE["advertisers"]}
            if owner and any(owners.get(adv) and owners.get(adv) != owner for adv in advertiser_ids):
                return _err("Pixel và tài khoản không cùng Business Center", 40002)
        with _lock:
            STATE["pixel_links"] = [row for row in STATE["pixel_links"] if row["pixel_id"] != pixel_id]
            STATE["pixel_links"].append(
                {"pixel_id": pixel_id, "advertiser_ids": advertiser_ids, "relation_status": relation, "bc_id": body.get("bc_id")}
            )
        return _ok({"pixel_id": pixel_id, "relation_status": relation, "advertiser_ids": advertiser_ids})

    return app


def budget_calls() -> list:
    with _lock:
        return list(STATE.get("budget_calls") or [])


def report_calls() -> list:
    with _lock:
        return list(STATE.get("report_calls") or [])


def status_calls() -> list:
    with _lock:
        return list(STATE.get("status_calls") or [])


def campaign_budget_calls() -> list:
    with _lock:
        return list(STATE.get("campaign_budget_calls") or [])


def set_fail_ids(mapping: dict | None) -> None:
    with _lock:
        STATE["fail_ids"] = dict(mapping or {})


def set_status_partial(ids: list | None) -> None:
    """20001: chỉ các id này nằm trong danh sách thành công."""
    with _lock:
        STATE["status_partial"] = None if ids is None else [str(item) for item in ids]


def _split_failures(ids: list[str]) -> tuple[list[str], list[str], dict, list[str]]:
    with _lock:
        spec = dict(STATE.get("fail_ids") or {})
    failed: list[str] = []
    ambiguous: list[str] = []
    errors: dict[str, str] = {}
    applied: list[str] = []
    for object_id in ids:
        row = spec.get(object_id)
        if not row:
            applied.append(object_id)
            continue
        errors[object_id] = str(row.get("message") or "Lỗi TikTok")
        if row.get("ambiguous"):
            ambiguous.append(object_id)
        else:
            failed.append(object_id)
    return failed, ambiguous, errors, applied


def start_in_thread(port: int) -> threading.Thread:
    app = create_mock_app()

    def _run() -> None:
        app.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False)

    thread = threading.Thread(target=_run, name="adflow-mock-tiktok", daemon=True)
    thread.start()
    return thread


if __name__ == "__main__":
    create_mock_app().run(host="127.0.0.1", port=8091, threaded=True, use_reloader=False)
