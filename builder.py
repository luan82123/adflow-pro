"""Dựng body TikTok Marketing API v1.3 từ spec wizard và kiểm tra trước khi gọi API."""

from __future__ import annotations

import copy
import json
import os
import re
import unicodedata
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

# QL-28 B: TikTok bắt buộc nhạc cho carousel. «AUTO» = lúc tạo, lấy nhạc TikTok gợi ý theo chính các ảnh đã tải lên tài khoản.
MUSIC_AUTO = "AUTO"
MUSIC_UPLOAD = "UPLOAD"  # nhạc MP3 người dùng tải từ máy: bulk tải lên từng TK ngay trước khi tạo

# Mỗi nhóm quảng cáo tối đa 50 nội dung. Vượt mức thì validate() từ chối, không tạo job.
MAX_CREATIVES_PER_ADGROUP = 50

def _combo(billing: list[str], bids: list[str]) -> dict:
    return {"billing_events": billing, "bid_types": bids}


# Ma trận Marketing API v1.3. Smart+ campaign/create chỉ nhận 3 objective.
OBJECTIVE_GROUPS = [
    ("awareness", "Nhận thức", ["REACH", "RF_REACH"]),
    ("consideration", "Cân nhắc", ["TRAFFIC", "VIDEO_VIEWS", "ENGAGEMENT", "APP_PROMOTION", "LEAD_GENERATION"]),
    ("conversion", "Chuyển đổi", ["WEB_CONVERSIONS", "PRODUCT_SALES", "GMV_MAX"]),
]
OBJECTIVE_MATRIX = {
    "REACH": {
        "group": "awareness",
        "label": "Tiếp cận",
        "description": "Cho thật nhiều người thấy quảng cáo.",
        "smart_plus": False,
        "endpoint": "auction",
        "promotion_types": ["WEBSITE"],
        "goals": {"REACH": _combo(["CPM"], ["BID_TYPE_NO_BID", "BID_TYPE_CUSTOM"])},
        "placements": ["PLACEMENT_TIKTOK", "PLACEMENT_PANGLE"],
        "budget_modes": ["BUDGET_MODE_DAY", "BUDGET_MODE_TOTAL"],
        "schedule_types": ["SCHEDULE_FROM_NOW", "SCHEDULE_START_END"],
        "pixel": "hidden",
        "needs_landing": False,
    },
    "RF_REACH": {
        "group": "awareness",
        "label": "Tiếp cận và tần suất",
        "description": "Reach & Frequency. Lịch cố định, ngân sách trọn đời, chỉ TikTok, CPM.",
        "smart_plus": False,
        "endpoint": "rf",
        "promotion_types": ["WEBSITE_OR_DISPLAY"],
        "goals": {"REACH": _combo(["CPM"], ["BID_TYPE_CUSTOM"])},
        "placements": ["PLACEMENT_TIKTOK"],
        "budget_modes": ["BUDGET_MODE_TOTAL"],
        "schedule_types": ["SCHEDULE_START_END"],
        "pixel": "hidden",
        "needs_landing": False,
    },
    "TRAFFIC": {
        "group": "consideration",
        "label": "Lưu lượng truy cập",
        "description": "Đưa người xem tới website hoặc ứng dụng.",
        "smart_plus": False,
        "endpoint": "auction",
        "promotion_types": ["WEBSITE", "APP_ANDROID", "APP_IOS"],
        "goals": {
            "CLICK": _combo(["CPC"], ["BID_TYPE_NO_BID", "BID_TYPE_CUSTOM"]),
            "TRAFFIC_LANDING_PAGE_VIEW": _combo(["OCPM"], ["BID_TYPE_NO_BID", "BID_TYPE_CUSTOM"]),
        },
        "placements": ["PLACEMENT_TIKTOK", "PLACEMENT_PANGLE", "PLACEMENT_GLOBAL_APP_BUNDLE"],
        "budget_modes": ["BUDGET_MODE_DAY", "BUDGET_MODE_TOTAL", "BUDGET_MODE_INFINITE", "BUDGET_MODE_DYNAMIC_DAILY_BUDGET"],
        "schedule_types": ["SCHEDULE_FROM_NOW", "SCHEDULE_START_END"],
        "pixel": "optional",
        "needs_landing": True,
    },
    "VIDEO_VIEWS": {
        "group": "consideration",
        "label": "Lượt xem video",
        "description": "Tối ưu người xem video trên TikTok.",
        "smart_plus": False,
        "endpoint": "auction",
        "promotion_types": ["WEBSITE"],
        "goals": {
            "ENGAGED_VIEW": _combo(["CPV"], ["BID_TYPE_NO_BID", "BID_TYPE_CUSTOM"]),
            "ENGAGED_VIEW_FIFTEEN": _combo(["CPV"], ["BID_TYPE_NO_BID", "BID_TYPE_CUSTOM"]),
        },
        "placements": ["PLACEMENT_TIKTOK"],
        "budget_modes": ["BUDGET_MODE_DAY", "BUDGET_MODE_TOTAL"],
        "schedule_types": ["SCHEDULE_FROM_NOW", "SCHEDULE_START_END"],
        "pixel": "hidden",
        "needs_landing": False,
    },
    "ENGAGEMENT": {
        "group": "consideration",
        "label": "Tương tác cộng đồng",
        "description": "Tăng follower hoặc lượt xem trang cá nhân.",
        "smart_plus": False,
        "endpoint": "auction",
        "promotion_types": [],
        "goals": {
            "FOLLOWERS": _combo(["OCPM"], ["BID_TYPE_NO_BID", "BID_TYPE_CUSTOM"]),
            "PROFILE_VIEWS": _combo(["CPC"], ["BID_TYPE_NO_BID", "BID_TYPE_CUSTOM"]),
        },
        "placements": ["PLACEMENT_TIKTOK"],
        "budget_modes": ["BUDGET_MODE_DAY", "BUDGET_MODE_TOTAL"],
        "schedule_types": ["SCHEDULE_FROM_NOW", "SCHEDULE_START_END"],
        "pixel": "hidden",
        "needs_landing": False,
    },
    "APP_PROMOTION": {
        "group": "consideration",
        "label": "Quảng bá ứng dụng",
        "description": "Cài đặt mới hoặc tiếp thị lại người đã cài.",
        "smart_plus": True,
        "endpoint": "auction",
        "promotion_types": ["APP_ANDROID", "APP_IOS"],
        "app_promotion_types": ["APP_INSTALL", "APP_RETARGETING"],
        "goals": {
            "INSTALL": _combo(["OCPM"], ["BID_TYPE_NO_BID", "BID_TYPE_CUSTOM"]),
            "IN_APP_EVENT": _combo(["OCPM"], ["BID_TYPE_NO_BID", "BID_TYPE_CUSTOM"]),
            "VALUE": _combo(["OCPM"], ["BID_TYPE_NO_BID"]),
            "CLICK": _combo(["CPC"], ["BID_TYPE_NO_BID", "BID_TYPE_CUSTOM"]),
        },
        "placements": ["PLACEMENT_TIKTOK", "PLACEMENT_PANGLE"],
        "budget_modes": ["BUDGET_MODE_DAY", "BUDGET_MODE_TOTAL", "BUDGET_MODE_DYNAMIC_DAILY_BUDGET"],
        "schedule_types": ["SCHEDULE_FROM_NOW", "SCHEDULE_START_END"],
        "pixel": "hidden",
        "needs_landing": False,
    },
    "LEAD_GENERATION": {
        "group": "consideration",
        "label": "Tạo khách hàng tiềm năng",
        "description": "Form tức thì trên TikTok hoặc form trên website.",
        "smart_plus": True,
        "endpoint": "auction",
        "promotion_types": ["LEAD_GENERATION"],
        "goals": {
            "LEAD_GENERATION": _combo(["OCPM"], ["BID_TYPE_NO_BID", "BID_TYPE_CUSTOM"]),
            "CONVERT": _combo(["OCPM"], ["BID_TYPE_NO_BID", "BID_TYPE_CUSTOM"]),
        },
        "placements": ["PLACEMENT_TIKTOK", "PLACEMENT_PANGLE"],
        "budget_modes": ["BUDGET_MODE_DAY", "BUDGET_MODE_TOTAL"],
        "schedule_types": ["SCHEDULE_FROM_NOW", "SCHEDULE_START_END"],
        "pixel": "optional",
        "needs_landing": True,
    },
    "WEB_CONVERSIONS": {
        "group": "conversion",
        "label": "Chuyển đổi website",
        "description": "Bán hàng hoặc đăng ký trên website. Smart+ hỗ trợ.",
        "smart_plus": True,
        "endpoint": "auction",
        "promotion_types": ["WEBSITE"],
        "sales_destinations": ["WEBSITE", "APP", "WEB_AND_APP"],
        "goals": {
            "CONVERT": _combo(["OCPM"], ["BID_TYPE_NO_BID", "BID_TYPE_CUSTOM"]),
            "VALUE": _combo(["OCPM"], ["BID_TYPE_NO_BID"]),
            "CLICK": _combo(["CPC"], ["BID_TYPE_NO_BID", "BID_TYPE_CUSTOM"]),
        },
        "placements": ["PLACEMENT_TIKTOK", "PLACEMENT_PANGLE"],
        "budget_modes": ["BUDGET_MODE_DAY", "BUDGET_MODE_TOTAL", "BUDGET_MODE_DYNAMIC_DAILY_BUDGET"],
        "schedule_types": ["SCHEDULE_FROM_NOW", "SCHEDULE_START_END"],
        "pixel": "required",
        "needs_landing": True,
    },
    "PRODUCT_SALES": {
        "group": "conversion",
        "label": "Bán sản phẩm",
        "description": "Catalog hoặc TikTok Shop. Không nằm trong Smart+ campaign/create.",
        "smart_plus": False,
        "endpoint": "auction",
        "promotion_types": ["WEBSITE", "VIDEO_SHOPPING", "LIVE_SHOPPING"],
        "product_sources": ["CATALOG", "STORE"],
        "goals": {
            "CONVERT": _combo(["OCPM"], ["BID_TYPE_NO_BID", "BID_TYPE_CUSTOM"]),
            "VALUE": _combo(["OCPM"], ["BID_TYPE_NO_BID"]),
            "CLICK": _combo(["CPC"], ["BID_TYPE_NO_BID", "BID_TYPE_CUSTOM"]),
        },
        "placements": ["PLACEMENT_TIKTOK"],
        "budget_modes": ["BUDGET_MODE_DAY", "BUDGET_MODE_TOTAL"],
        "schedule_types": ["SCHEDULE_FROM_NOW", "SCHEDULE_START_END"],
        "pixel": "required",
        "needs_landing": True,
    },
    "GMV_MAX": {
        "group": "conversion",
        "label": "GMV Max",
        "description": "Chiến dịch Shop tự động. POST /campaign/gmv_max/create/, không tạo nhóm quảng cáo.",
        "smart_plus": False,
        "endpoint": "gmv_max",
        "promotion_types": [],
        "shopping_ads_types": ["PRODUCT", "LIVE"],
        "goals": {},
        "placements": [],
        "budget_modes": ["BUDGET_MODE_DAY"],
        "schedule_types": ["SCHEDULE_FROM_NOW"],
        "pixel": "hidden",
        "needs_landing": False,
    },
}
def objective_label(key: str) -> str:
    return str((OBJECTIVE_MATRIX.get(key) or {}).get("label") or key or "")


def _has_pixel(adgroup: dict) -> bool:
    if str(adgroup.get("pixel_id") or "").strip():
        return True
    return any(str(value or "").strip() for value in (adgroup.get("pixel_by_account") or {}).values())


def optimization_event_required(objective: str, goal: str, has_pixel: bool) -> bool:
    """Chỉ CONVERT/VALUE kèm pixel, hoặc sự kiện trong app, mới được gửi optimization_event."""
    objective = str(objective or "")
    goal = str(goal or "")
    if goal in GOALS_WITHOUT_EVENT:
        return False
    if objective == "APP_PROMOTION" and goal in ("IN_APP_EVENT", "VALUE"):
        return True
    return goal in ("CONVERT", "VALUE") and has_pixel


def allowed_optimization_events(objective: str, goal: str) -> set[str]:
    if str(objective or "") == "APP_PROMOTION" and str(goal or "") in ("IN_APP_EVENT", "VALUE"):
        return set(APP_OPTIMIZATION_EVENTS)
    return set(OBJECTIVE_EVENTS.get(str(objective or "")) or [])


def mock_location_ids() -> set[str]:
    return {str(row["id"]) for row in LOCATIONS}


def mock_interest_ids() -> set[str]:
    return {str(row["id"]) for row in INTERESTS}


def apply_platform_targeting(spec: dict, mode: str, catalog: dict | None) -> str | None:
    """Không gửi mã vùng chưa kiểm chứng. Mock cũng map mọi quốc gia đã chọn. Catalog lỗi thì dùng mã vùng dự phòng."""
    adgroup = spec.setdefault("adgroup", {})
    catalog = catalog or fallback_catalog()
    regions = catalog.get("regions") or fallback_catalog()["regions"]
    current = [str(item) for item in _as_list(adgroup.get("location_ids")) if str(item) not in mock_location_ids()]
    raw_codes = adgroup.get("location_codes") or str(adgroup.get("location_code") or "VN")
    codes = []
    for part in _as_list(raw_codes):
        for piece in str(part).replace(";", ",").split(","):
            code = piece.strip().upper()
            if code and code not in codes:
                codes.append(code)
    if not codes:
        codes = ["VN"]
    by_code: dict[str, dict] = {}
    for row in regions:
        code = str(row.get("region_code") or "").upper()
        loc = str(row.get("location_id") or "")
        if not code or not loc or loc in mock_location_ids():
            continue
        level = str(row.get("level") or "COUNTRY").upper()
        prev = by_code.get(code)
        if prev is None or (level == "COUNTRY" and str(prev.get("level") or "COUNTRY").upper() != "COUNTRY"):
            by_code[code] = row
    mapped = []
    for code in codes:
        match = by_code.get(code)
        loc = ""
        if match and str(match.get("location_id") or "") and str(match.get("location_id")) not in mock_location_ids():
            loc = str(match.get("location_id"))
        if loc and loc not in mapped and loc not in current:
            mapped.append(loc)
            if match.get("fallback"):
                spec.setdefault("_warnings", []).append(catalog.get("warning") or FALLBACK_TARGETING_WARNING)
        elif not loc:
            label = _country_label(code)
            spec.setdefault("_warnings", []).append(
                f"Bỏ qua {label}: TikTok chưa trả mã vùng cho quốc gia này, nên không gửi mã chưa kiểm chứng."
            )
    adgroup["location_ids"] = current + mapped
    if str(mode or "mock") == "mock":
        return None
    known = {str(row.get("id")) for row in (catalog.get("interests") or []) if row.get("id")}
    interests = [str(item) for item in _as_list(adgroup.get("interest_category_ids")) if str(item) not in mock_interest_ids()]
    if interests and not known:
        return "Đã chọn interest nhưng không đối chiếu được danh mục TikTok. Bỏ interest hoặc chờ danh mục."
    if known:
        unknown = [item for item in interests if item not in known]
        if unknown:
            return f"Interest {unknown[0]} không có trong danh mục TikTok."
        interests = [item for item in interests if item in known]
    elif catalog.get("fallback"):
        spec.setdefault("_warnings", []).append("Không gắn interest vì TikTok không trả danh mục.")
    adgroup["interest_category_ids"] = interests
    return None


def load_targeting_catalog(store, api, advertiser_id: str, mode: str, objective: str, placements: list[str]) -> tuple[dict | None, str | None]:
    """Cache /tool/region/ và /tool/interest_category/ theo tài khoản và chế độ."""
    key = f"targeting:{mode}:{advertiser_id}"
    cached = store.get_setting(key) if store else ""
    if cached:
        try:
            parsed = json.loads(cached)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict) and parsed.get("regions"):
            return parsed, None
    try:
        region = api.tool_region(str(advertiser_id), placements or ["PLACEMENT_TIKTOK"], objective or "TRAFFIC")
        interests = api.tool_interest_category(str(advertiser_id))
    except Exception:
        catalog = fallback_catalog()
        if store:
            store.set_setting(key, json.dumps(catalog, ensure_ascii=False))
        return catalog, catalog["warning"]
    rows = region.get("region_info") or region.get("list") or []
    interest_rows = interests.get("interest_categories") or interests.get("list") or []
    catalog = {
        "regions": [
            {
                "location_id": str(row.get("location_id") or row.get("id") or ""),
                "name": row.get("name") or "",
                "region_code": row.get("region_code") or "",
                "level": str(row.get("level") or row.get("region_level") or ""),
                "parent_id": str(row.get("parent_id") or ""),
            }
            for row in rows
            if row.get("location_id") or row.get("id")
        ],
        "interests": [
            {
                "id": str(row.get("interest_category_id") or row.get("id") or ""),
                "name": row.get("interest_category_name") or row.get("name") or "",
                "parent_name": row.get("parent_name") or "",
                "level": row.get("level") or "",
            }
            for row in interest_rows
            if row.get("interest_category_id") or row.get("id")
        ],
    }
    if store:
        store.set_setting(key, json.dumps(catalog, ensure_ascii=False))
    return catalog, None


def _drop_empty_lists(body: dict) -> None:
    for key in EMPTY_TARGETING_KEYS:
        if key in body and not body[key]:
            body.pop(key, None)


LEGACY_OBJECTIVES = list(OBJECTIVE_MATRIX)
SMART_PLUS_OBJECTIVES = [key for key, item in OBJECTIVE_MATRIX.items() if item["smart_plus"]]
UI_LABELS = {
    "BUDGET_MODE_DAY": "Ngân sách ngày",
    "BUDGET_MODE_TOTAL": "Ngân sách trọn đời",
    "BUDGET_MODE_INFINITE": "Không giới hạn",
    "BUDGET_MODE_DYNAMIC_DAILY_BUDGET": "Ngân sách ngày linh hoạt",
    "PLACEMENT_TYPE_AUTOMATIC": "Vị trí tự động",
    "PLACEMENT_TYPE_NORMAL": "Tự chọn vị trí",
    "PLACEMENT_TIKTOK": "TikTok",
    "PLACEMENT_PANGLE": "Pangle",
    "PLACEMENT_GLOBAL_APP_BUNDLE": "Global App Bundle",
    "WEBSITE": "Website",
    "APP_ANDROID": "Ứng dụng Android",
    "APP_IOS": "Ứng dụng iOS",
    "LEAD_GENERATION": "Form khách hàng",
    "VIDEO_SHOPPING": "Video Shopping",
    "LIVE_SHOPPING": "Live Shopping",
    "CLICK": "Lượt nhấp",
    "TRAFFIC_LANDING_PAGE_VIEW": "Lượt xem trang đích",
    "REACH": "Tiếp cận",
    "ENGAGED_VIEW": "Xem video có tương tác",
    "ENGAGED_VIEW_FIFTEEN": "Xem 15 giây",
    "FOLLOWERS": "Follower",
    "PROFILE_VIEWS": "Xem trang cá nhân",
    "INSTALL": "Cài đặt",
    "IN_APP_EVENT": "Sự kiện trong ứng dụng",
    "VALUE": "Giá trị",
    "CONVERT": "Chuyển đổi",
    "CPC": "CPC",
    "OCPM": "oCPM",
    "CPM": "CPM",
    "CPV": "CPV",
    "BID_TYPE_NO_BID": "Phân phối tối đa",
    "BID_TYPE_CUSTOM": "Giá thầu thủ công",
    "APP_INSTALL": "Cài đặt mới",
    "APP_RETARGETING": "Tiếp thị lại",
    "CATALOG": "Catalog",
    "STORE": "TikTok Shop",
    "PRODUCT": "Sản phẩm",
    "LIVE": "Livestream",
    "SCHEDULE_FROM_NOW": "Chạy từ bây giờ",
    "SCHEDULE_START_END": "Ngày bắt đầu và kết thúc",
}
SALES_DESTINATIONS = ["WEBSITE", "APP", "WEB_AND_APP"]
# Dạng "After" của Website Conversions. Xoá cả hai khoá nếu Live từ chối SALES
# và cần dạng còn lại (không sales_destination, không virtual_objective_type).
SALES_WEBSITE_CAMPAIGN = {
    "virtual_objective_type": "SALES",
    "sales_destination": "WEBSITE",
}
# Smart+ /smart_plus/campaign/create/ không có virtual_objective_type.
# Không gắn với SALES_WEBSITE_CAMPAIGN: xoá hằng thủ công không được làm Smart+ mất dest.
SMART_SALES_WEBSITE_CAMPAIGN = {
    "sales_destination": "WEBSITE",
}


def web_and_app_allowed() -> bool:
    """WEB_AND_APP chỉ khi có cờ allowlist. Mặc định tắt."""
    return os.environ.get("ADFLOW_WEB_AND_APP", "").strip().lower() in ("1", "true", "on")


def campaign_fields_for_objective(objective: str, sales_destination: str = "", mode: str = "manual") -> dict:
    """Một bảng: objective + mode → trường campaign. Objective khác không nhận trường Sales."""
    dest = str(sales_destination or "")
    if objective != "WEB_CONVERSIONS":
        return {}
    if mode == "smart_plus":
        if dest == "WEB_AND_APP" and web_and_app_allowed():
            return {"sales_destination": "WEB_AND_APP"}
        return dict(SMART_SALES_WEBSITE_CAMPAIGN)
    if dest in ("", "WEBSITE"):
        return dict(SALES_WEBSITE_CAMPAIGN)
    if dest == "WEB_AND_APP" and web_and_app_allowed():
        return {"virtual_objective_type": "SALES", "sales_destination": "WEB_AND_APP"}
    return {}


def legacy_sales_destination_error(spec: dict) -> str:
    """Mẫu cũ APP / WEB_AND_APP. Một câu, không lặp."""
    campaign = (spec or {}).get("campaign") or {}
    if (campaign.get("objective_type") or "") != "WEB_CONVERSIONS":
        return ""
    dest = str(campaign.get("sales_destination") or "")
    if dest == "APP":
        return "Đích App cần mục tiêu Bán sản phẩm + Catalog."
    if dest == "WEB_AND_APP" and not web_and_app_allowed():
        return "Đích Web và App chưa được bật."
    return ""


class SalesPayloadError(Exception):
    """Payload chiến dịch lệch bảng Sales. Không gọi TikTok."""


def sales_campaign_error(body: dict, endpoint: str = "") -> str:
    """Thủ công: có dest khi và chỉ khi virtual = SALES. Smart+: cấm virtual, WEB_CONVERSIONS bắt buộc dest."""
    has_dest = "sales_destination" in (body or {}) and str((body or {}).get("sales_destination") or "") != ""
    virtual = str((body or {}).get("virtual_objective_type") or "")
    objective = str((body or {}).get("objective_type") or "")
    smart = "smart_plus" in str(endpoint or "")
    if smart:
        if virtual:
            return "Payload Smart+ không được có virtual_objective_type. Không gửi."
        if objective == "WEB_CONVERSIONS":
            allowed = {"WEBSITE"}
            if web_and_app_allowed():
                allowed.add("WEB_AND_APP")
            if str((body or {}).get("sales_destination") or "") not in allowed:
                return "Payload Smart+ thiếu sales_destination hợp lệ cho Website. Không gửi."
        elif has_dest:
            return "Payload Smart+: mục tiêu này không dùng sales_destination. Không gửi."
        return ""
    if has_dest != (virtual == "SALES"):
        return "Payload chiến dịch lệch: sales_destination chỉ đi cùng virtual_objective_type SALES. Không gửi."
    if virtual and virtual != "SALES":
        return "Payload chiến dịch lệch: virtual_objective_type phải là SALES. Không gửi."
    if (has_dest or virtual) and objective not in {"WEB_CONVERSIONS", "PRODUCT_SALES"}:
        return "Payload chiến dịch lệch: mục tiêu này không dùng Sales. Không gửi."
    return ""
APP_PROMOTION_TYPES = ["APP_INSTALL", "APP_RETARGETING", "MINIS"]
BUDGET_MODES = [
    "BUDGET_MODE_DAY",
    "BUDGET_MODE_TOTAL",
    "BUDGET_MODE_INFINITE",
    "BUDGET_MODE_DYNAMIC_DAILY_BUDGET",
]
PLACEMENT_TYPES = ["PLACEMENT_TYPE_AUTOMATIC", "PLACEMENT_TYPE_NORMAL"]
PLACEMENTS = ["PLACEMENT_TIKTOK", "PLACEMENT_PANGLE", "PLACEMENT_GLOBAL_APP_BUNDLE"]
BID_TYPES = ["BID_TYPE_NO_BID", "BID_TYPE_CUSTOM"]
BILLING_EVENTS = ["OCPM", "CPC"]
OPTIMIZATION_GOALS = [
    "CLICK",
    "CONVERT",
    "INSTALL",
    "IN_APP_EVENT",
    "VALUE",
    "TRAFFIC_LANDING_PAGE_VIEW",
    "CONVERSATION",
    "LEAD_GENERATION",
    "REACH",
    "SHOW",
]
PROMOTION_TYPES = [
    "WEBSITE",
    "APP_ANDROID",
    "APP_IOS",
    "LEAD_GENERATION",
    "LEAD_GEN_CLICK_TO_TT_DIRECT_MESSAGE",
    "LEAD_GEN_CLICK_TO_CALL",
]
GENDERS = ["GENDER_UNLIMITED", "GENDER_MALE", "GENDER_FEMALE"]
AGE_GROUPS = ["AGE_13_17", "AGE_18_24", "AGE_25_34", "AGE_35_44", "AGE_45_54", "AGE_55_100"]
SCHEDULE_TYPES = ["SCHEDULE_FROM_NOW", "SCHEDULE_START_END"]
IDENTITY_TYPES = ["CUSTOMIZED_USER", "AUTH_CODE", "TT_USER", "BC_AUTH_TT"]
AD_FORMATS = ["SINGLE_VIDEO", "SINGLE_IMAGE", "CAROUSEL_ADS"]
CTA_VALUES = [
    "LEARN_MORE",
    "SHOP_NOW",
    "SIGN_UP",
    "DOWNLOAD_NOW",
    "CONTACT_US",
    "APPLY_NOW",
    "BOOK_NOW",
    "ORDER_NOW",
    "SUBSCRIBE",
    "WATCH_MORE",
    "PLAY_GAME",
    "INSTALL_NOW",
    "VIEW_NOW",
]
OPTIMIZATION_EVENTS = [
    "COMPLETE_PAYMENT",
    "ADD_TO_CART",
    "INITIATE_ORDER",
    "ON_WEB_ORDER",
    "ON_WEB_CART",
    "ON_WEB_DETAIL",
    "ON_WEB_REGISTER",
    "ON_WEB_SUBSCRIBE",
    "BUTTON",
    "FORM",
    "CONSULT",
    "SHOPPING",
]
EVENT_LABELS = {
    "COMPLETE_PAYMENT": "Complete Payment · thanh toán",
    "SHOPPING": "Shopping · mua hàng",
    "ADD_TO_CART": "Add to cart · thêm vào giỏ",
    "ON_WEB_CART": "Add to cart · thêm vào giỏ",
    "INITIATE_ORDER": "Initiate checkout",
    "ON_WEB_ORDER": "Initiate checkout",
    "ON_WEB_DETAIL": "View content",
    "FORM": "Submit form · gửi form",
    "ON_WEB_REGISTER": "Đăng ký trên web",
    "CONSULT": "Tư vấn",
    "BUTTON": "Bấm nút",
    "ON_WEB_SUBSCRIBE": "Đăng ký nhận tin",
}
# Sự kiện tối ưu được phép theo objective. Dropdown chỉ hiện giao với events của pixel.
OBJECTIVE_EVENTS = {
    "WEB_CONVERSIONS": ["COMPLETE_PAYMENT", "SHOPPING", "ADD_TO_CART", "ON_WEB_CART", "INITIATE_ORDER", "ON_WEB_ORDER", "ON_WEB_DETAIL", "BUTTON", "ON_WEB_REGISTER"],
    "PRODUCT_SALES": ["COMPLETE_PAYMENT", "SHOPPING", "ADD_TO_CART", "ON_WEB_CART", "INITIATE_ORDER", "ON_WEB_ORDER"],
    "LEAD_GENERATION": ["FORM", "ON_WEB_REGISTER", "CONSULT", "ON_WEB_SUBSCRIBE", "BUTTON"],
}
# Sự kiện trong app, không phải pixel web. TikTok từ chối COMPLETE_PAYMENT khi goal là CLICK.
APP_OPTIMIZATION_EVENTS = [
    "ACTIVE",
    "ACTIVE_PAY",
    "ACTIVE_REGISTER",
    "IN_APP_CART",
    "IN_APP_DETAIL_UV",
    "LAUNCH_APP",
    "LOGIN",
    "COMPLETE_TUTORIAL",
    "REGISTRATION",
    "SUBSCRIBE",
    "UPDATE_LEVEL",
]
# Goal không nhận optimization_event. Gửi COMPLETE_PAYMENT với TRAFFIC/CLICK bị 40002.
GOALS_WITHOUT_EVENT = {
    "CLICK",
    "TRAFFIC_LANDING_PAGE_VIEW",
    "REACH",
    "SHOW",
    "ENGAGED_VIEW",
    "ENGAGED_VIEW_FIFTEEN",
    "FOLLOWERS",
    "PROFILE_VIEWS",
    "INSTALL",
    "LEAD_GENERATION",
}
EMPTY_TARGETING_KEYS = (
    "interest_category_ids",
    "interest_keyword_ids",
    "action_category_ids",
    "action_categories",
    "audience_ids",
    "excluded_audience_ids",
    "operating_systems",
    "device_model_ids",
    "carrier_ids",
)
LANGUAGES = ["vi", "en", "th", "id", "zh", "ja", "ko"]
OPERATION_STATUSES = ["DISABLE", "ENABLE"]

# location_id của TikTok là mã GeoNames mà /tool/region/ trả về.
# US 6252001 có trong ví dụ v1.3. Các mã quốc gia còn lại là cùng bộ GeoNames.
# Không bịa mã tỉnh. Sandbox thường 404 công cụ region nên dùng bảng này và cảnh báo trên UI.
COUNTRY_NAMES = {
    "VN": "Việt Nam",
    "TH": "Thái Lan",
    "ID": "Indonesia",
    "MY": "Malaysia",
    "PH": "Philippines",
    "SG": "Singapore",
    "JP": "Nhật Bản",
    "KR": "Hàn Quốc",
    "US": "Hoa Kỳ",
    "GB": "Vương quốc Anh",
    "KH": "Campuchia",
    "LA": "Lào",
    "MM": "Myanmar",
    "TW": "Đài Loan",
    "HK": "Hồng Kông",
    "AU": "Úc",
    "NZ": "New Zealand",
    "CA": "Canada",
    "DE": "Đức",
    "FR": "Pháp",
    "IT": "Ý",
    "ES": "Tây Ban Nha",
    "NL": "Hà Lan",
    "IE": "Ireland",
    "BR": "Brazil",
    "MX": "Mexico",
    "SA": "Ả Rập Xê Út",
    "AE": "Các Tiểu vương quốc Ả Rập Thống nhất",
    "TR": "Thổ Nhĩ Kỳ",
}


def _country_label(code: str) -> str:
    name = COUNTRY_NAMES.get(code) or code
    return f"{name} ({code})" if name != code else code


FALLBACK_REGIONS = [
    {"location_id": "1562822", "region_code": "VN", "name": "Vietnam", "fallback": True},
    {"location_id": "6252001", "region_code": "US", "name": "United States", "fallback": True},
    {"location_id": "1605651", "region_code": "TH", "name": "Thailand", "fallback": True},
    {"location_id": "1643084", "region_code": "ID", "name": "Indonesia", "fallback": True},
    {"location_id": "1861060", "region_code": "JP", "name": "Japan", "fallback": True},
    {"location_id": "1880251", "region_code": "SG", "name": "Singapore", "fallback": True},
    {"location_id": "2635167", "region_code": "GB", "name": "United Kingdom", "fallback": True},
    {"location_id": "1694008", "region_code": "PH", "name": "Philippines", "fallback": True},
    {"location_id": "1733045", "region_code": "MY", "name": "Malaysia", "fallback": True},
    {"location_id": "1835841", "region_code": "KR", "name": "South Korea", "fallback": True},
]
FALLBACK_TARGETING_WARNING = (
    "TikTok không mở /tool/region/ và /tool/interest_category/ (thường là HTTP 404 trên Sandbox). "
    "Dùng mã vùng GeoNames dự phòng, không gắn interest."
)


def fallback_catalog() -> dict:
    return {"regions": list(FALLBACK_REGIONS), "interests": [], "fallback": True, "warning": FALLBACK_TARGETING_WARNING}


LOCATIONS = [
    {"id": "704000000000000001", "name": "Việt Nam"},
    {"id": "704000000000000002", "name": "Hà Nội"},
    {"id": "704000000000000003", "name": "TP. Hồ Chí Minh"},
    {"id": "704000000000000004", "name": "Đà Nẵng"},
    {"id": "704000000000000005", "name": "Hải Phòng"},
    {"id": "704000000000000006", "name": "Cần Thơ"},
]
INTERESTS = [
    {"id": "1001", "name": "Làm đẹp"},
    {"id": "1002", "name": "Thời trang"},
    {"id": "1003", "name": "Công nghệ"},
    {"id": "1004", "name": "Ẩm thực"},
    {"id": "1005", "name": "Du lịch"},
    {"id": "1006", "name": "Tài chính"},
    {"id": "1007", "name": "Giáo dục"},
    {"id": "1008", "name": "Mẹ và bé"},
]


# Rust giữ utm bật khi người dùng nhập, và dark_post tắt cho đến khi chọn.
# Bản pycdc đảo hai cờ này; không dùng hướng đó.
DEFAULT_TEMPLATE = {
    "utm_source": "tiktok",
    "utm_medium": "paid",
    "utm_campaign": "",
    "utm_content": "",
    "dark_post": False,
}

CURRENCY_DAILY_MIN = {"VND": 200_000, "USD": 20, "GBP": 20, "EUR": 20}
CURRENCIES = ("VND", "USD", "GBP", "EUR")
SPARK_IDENTITY_TYPES = ("TT_USER", "BC_AUTH_TT", "AUTH_CODE")
PUSH_IDENTITY_TYPES = ("TT_USER", "BC_AUTH_TT")


# TikTok (29/11, «Budget mode is invalid»): khi bật CBO, ngân sách chiến dịch chỉ nhận BUDGET_MODE_TOTAL hoặc
# BUDGET_MODE_DYNAMIC_DAILY_BUDGET với các mục tiêu dưới. Ngân sách ngày (BUDGET_MODE_DAY) bị từ chối.
# REACH / VIDEO_VIEWS / ENGAGEMENT vẫn dùng BUDGET_MODE_DAY (ngân sách ngày linh hoạt ở đó cần TikTok mở riêng).
CBO_DYNAMIC_DAILY_OBJECTIVES = frozenset({"TRAFFIC", "APP_PROMOTION", "WEB_CONVERSIONS", "LEAD_GENERATION", "PRODUCT_SALES"})


def cbo_campaign_budget_mode(mode: str, cbo: bool, objective: str) -> str:
    """Chế độ ngân sách gửi lên TikTok khi tạo chiến dịch. Chỉ đổi ngày → ngày linh hoạt khi CBO bật."""
    if cbo and mode == "BUDGET_MODE_DAY" and objective in CBO_DYNAMIC_DAILY_OBJECTIVES:
        return "BUDGET_MODE_DYNAMIC_DAILY_BUDGET"
    return mode


def empty_spec() -> dict:
    return {
        "mode": "manual",
        "campaign": {
            "campaign_name": "",
            "objective_type": "TRAFFIC",
            "budget_optimize_on": True,
            "budget_mode": "BUDGET_MODE_DAY",
            "budget": 0,
            "operation_status": "DISABLE",
            "sales_destination": "WEBSITE",
            "app_promotion_type": "APP_INSTALL",
            "campaign_product_source": "CATALOG",
            "shopping_ads_type": "PRODUCT",
        },
        "adgroup": {
            "adgroup_name": "",
            "placement_type": "PLACEMENT_TYPE_NORMAL",
            "placements": ["PLACEMENT_TIKTOK"],
            "promotion_type": "WEBSITE",
            "optimization_goal": "CLICK",
            "billing_event": "CPC",
            "bid_type": "BID_TYPE_NO_BID",
            "bid_price": 0,
            "conversion_bid_price": 0,
            "budget_mode": "BUDGET_MODE_DAY",
            "budget": 0,
            "schedule_type": "SCHEDULE_FROM_NOW",
            "schedule_start_time": "",
            "schedule_end_time": "",
            "dayparting": "",
            "location_ids": ["704000000000000001"],
            "age_groups": ["AGE_18_24", "AGE_25_34"],
            "gender": "GENDER_UNLIMITED",
            "languages": ["vi"],
            "interest_category_ids": [],
            "audience_ids": [],
            "operating_systems": [],
            "pixel_id": "",
            "pixel_mode": "per_account",
            "pixel_match": "",
            "pixel_by_account": {},
            "promotion_target_type": "",
            "optimization_event": "",
            "custom_conversion_id": "",
            "pacing": "PACING_MODE_SMOOTH",
            "targeting_optimization_mode": "MANUAL",
        },
        "ad": {
            "ad_name": "",
            "identity_type": "CUSTOMIZED_USER",
            "identity_id": "",
            "display_name": "",
            "auth_code": "",
            "ad_format": "SINGLE_VIDEO",
            "image_ids": [],
            "carousel_media": [],
            "music_id": "",
            "music_media": "",
            "video_id": "",
            "image_id": "",
            "ad_texts": [""],
            "call_to_action": "LEARN_MORE",
            "landing_page_url": "",
            "utm_source": DEFAULT_TEMPLATE["utm_source"],
            "utm_medium": DEFAULT_TEMPLATE["utm_medium"],
            "utm_campaign": DEFAULT_TEMPLATE["utm_campaign"],
            "utm_content": DEFAULT_TEMPLATE["utm_content"],
            "dark_post": DEFAULT_TEMPLATE["dark_post"],
            "operation_status": "DISABLE",
        },
    }


def fill_name_tokens(spec: dict, account_name: str, advertiser_id: str, index=0, currency: str = "") -> dict:
    """Điền {account_name}, {date}, {index}… trước khi gửi TikTok."""
    from datetime import datetime

    today = datetime.now().strftime("%Y-%m-%d")

    def sub(text: str, campaign_name: str = "") -> str:
        return (
            (text or "")
            .replace("{account_name}", account_name or str(advertiser_id))
            .replace("{advertiser_id}", str(advertiser_id))
            .replace("{date}", today)
            .replace("{index}", str(index))
            .replace("{currency}", currency or "")
            .replace("{campaign_name}", campaign_name)
        )

    campaign = spec.setdefault("campaign", {})
    campaign["campaign_name"] = sub(str(campaign.get("campaign_name") or ""))
    group = spec.setdefault("adgroup", {})
    group["adgroup_name"] = sub(str(group.get("adgroup_name") or ""), campaign["campaign_name"])
    ad = spec.setdefault("ad", {})
    if ad.get("ad_name"):
        ad["ad_name"] = sub(str(ad.get("ad_name") or ""), campaign["campaign_name"])
    if ad.get("landing_page_url"):
        ad["landing_page_url"] = substitute_url_tokens(
            str(ad.get("landing_page_url") or ""),
            {
                "account_name": account_name or str(advertiser_id),
                "advertiser_id": str(advertiser_id),
                "date": today,
                "index": str(index),
                "currency": currency or "",
                "campaign_name": campaign["campaign_name"],
                "adgroup_name": group["adgroup_name"],
                "ad_name": str(ad.get("ad_name") or ""),
            },
        )
    return spec


def merge(spec: dict, overrides: dict | None) -> dict:
    merged = copy.deepcopy(spec)
    overrides = overrides or {}
    if overrides.get("campaign_name"):
        merged["campaign"]["campaign_name"] = overrides["campaign_name"]
    budget_blocked = any("chưa có ngân sách" in str(item) for item in (merged.get("_errors") or []))
    if overrides.get("budget") not in (None, "") and not budget_blocked:
        # Vá nợ RC (adflow-pro-rc-check-budget-merge.md): chỉ nhận số hữu hạn > 0.
        # 0 / âm / NaN / inf / chữ thành _errors để runner dừng trước POST (fail-closed),
        # thay vì gửi số khác số Guard đã xét.
        amount = _num(overrides["budget"], default=-1.0)
        if amount <= 0:
            merged.setdefault("_errors", []).append("Ngân sách không hợp lệ.")
            amount = None
        if amount is not None:
            if merged["campaign"].get("budget_optimize_on"):
                merged["campaign"]["budget"] = amount
            else:
                merged["adgroup"]["budget"] = amount
    if overrides.get("landing_page_url"):
        merged["ad"]["landing_page_url"] = overrides["landing_page_url"]
    if "pixel_id" in overrides:
        merged["adgroup"]["pixel_id"] = overrides.get("pixel_id") or ""
        merged["adgroup"]["pixel_by_account"] = {}
        merged["adgroup"]["pixel_match"] = ""
    if overrides.get("optimization_event"):
        merged["adgroup"]["optimization_event"] = overrides["optimization_event"]
    ad = merged.setdefault("ad", {})
    if overrides.get("identity_type") and overrides.get("identity_id"):
        ad["identity_type"] = str(overrides.get("identity_type") or "")
        ad["identity_id"] = str(overrides.get("identity_id") or "")
        if "identity_authorized_bc_id" in overrides:
            ad["identity_authorized_bc_id"] = str(overrides.get("identity_authorized_bc_id") or "")
    else:
        raw_identity = str(overrides.get("identity") or "")
        if raw_identity:
            parts = raw_identity.split("|")
            if len(parts) >= 2 and parts[1].strip():
                ad["identity_type"] = parts[0].strip() or ad.get("identity_type") or "TT_USER"
                ad["identity_id"] = parts[1].strip()
                if len(parts) >= 3:
                    ad["identity_authorized_bc_id"] = parts[2].strip()
    if overrides.get("interest_category_ids"):
        raw_interests = overrides["interest_category_ids"]
        if isinstance(raw_interests, str):
            raw_interests = [part.strip() for part in raw_interests.split(",") if part.strip()]
        merged["adgroup"]["interest_category_ids"] = [str(item) for item in raw_interests if str(item).strip()]
    return merged


URL_TOKEN_NAMES = (
    "campaign_name",
    "adgroup_name",
    "ad_name",
    "account_name",
    "advertiser_id",
    "date",
    "index",
    "currency",
)


def _expose_braces(value: str) -> str:
    """Chỉ biến thành ngoặc: token trong URL, và %257B / %25257B (mã hóa kép, ba lớp).

    %7B đơn trong query JSON (không phải tên token) giữ nguyên, không bị từ chối.
    """
    current = str(value or "")
    for _ in range(4):
        nxt = re.sub(r"%257[Bb]", "{", current)
        nxt = re.sub(r"%257[Dd]", "}", nxt)
        nxt = re.sub(r"%25(?=25+7[BbDd])", "%", nxt)
        if nxt == current:
            break
        current = nxt
    current = re.sub(r"%7[Bb]([A-Za-z_][A-Za-z0-9_]*)%7[Dd]", r"{\1}", current, flags=re.IGNORECASE)
    return current


def substitute_url_tokens(value: str, tokens: dict) -> str:
    """Thay {token} và %7Btoken%7D đã biết bằng giá trị đã URL-encode."""

    def repl(match: re.Match) -> str:
        name = match.group(1)
        if name not in tokens:
            return match.group(0)
        return quote(str(tokens.get(name) or ""), safe="")

    return re.sub(r"\{([A-Za-z0-9_]+)\}", repl, _expose_braces(value))


def _strip_url_braces(value: str) -> str:
    text = _expose_braces(value)
    text = re.sub(r"\{[A-Za-z0-9_]+\}", "", text)
    return text.replace("{", "").replace("}", "")


def _catalog_product_sales(spec: dict) -> bool:
    campaign = spec.get("campaign") or {}
    adgroup = spec.get("adgroup") or {}
    if str(campaign.get("objective_type") or "") != "PRODUCT_SALES":
        return False
    if str(campaign.get("campaign_product_source") or "") != "CATALOG":
        return False
    return bool(str(adgroup.get("catalog_id") or "").strip())


def apply_catalog_shopping(spec: dict, account_bc_id: str = "") -> None:
    """Điền shopping_ads_type VIDEO và mã BC của danh mục trước khi gửi."""
    if not _catalog_product_sales(spec):
        return
    adgroup = spec.setdefault("adgroup", {})
    adgroup["shopping_ads_type"] = "VIDEO"
    if str(adgroup.get("shopping_ads_retargeting_type") or "").strip().upper() not in CATALOG_RETARGETING:
        adgroup["shopping_ads_retargeting_type"] = "OFF"
    if not str(adgroup.get("catalog_authorized_bc_id") or "").strip() and str(account_bc_id or "").strip():
        adgroup["catalog_authorized_bc_id"] = str(account_bc_id)


def catalog_live_block(spec: dict, account_bc_id: str = "") -> str | None:
    """Live không được gửi PRODUCT_SALES theo danh mục khi thiếu trường v1.3 bắt buộc."""
    if not _catalog_product_sales(spec):
        return None
    adgroup = spec.get("adgroup") or {}
    missing = []
    if str(adgroup.get("shopping_ads_type") or "") != "VIDEO":
        missing.append("shopping_ads_type")
    if str(adgroup.get("shopping_ads_retargeting_type") or "").strip().upper() not in CATALOG_RETARGETING:
        missing.append("shopping_ads_retargeting_type")
    if not str(adgroup.get("catalog_authorized_bc_id") or account_bc_id or "").strip():
        missing.append("catalog_authorized_bc_id")
    if not missing:
        return None
    return (
        "Không chạy Sandbox hoặc Live. Chiến dịch bán sản phẩm theo danh mục thiếu "
        + " và ".join(missing)
        + ". Chọn Business Center của danh mục và lưu lại trước khi chạy."
    )


def shown_cta(template, is_new: bool = False) -> str:
    """Giá trị CTA trên form phải là giá trị sẽ gửi. Mẫu cũ chưa lưu CTA thì là LEARN_MORE."""
    data = template.as_dict() if hasattr(template, "as_dict") else dict(template or {})
    explicit = {str(item) for item in (data.get("explicit_fields") or [])}
    value = str(data.get("cta") or "").strip()
    if is_new or "cta" in explicit:
        if value in CTA_VALUES:
            return value
        return "SHOP_NOW" if is_new else "LEARN_MORE"
    return "LEARN_MORE"


CATALOG_RETARGETING = {"OFF", "LAB1", "LAB2", "LAB3"}


def catalog_retargeting(value) -> str:
    """v1.3 adgroup/create bắt buộc shopping_ads_retargeting_type cho quảng cáo VIDEO theo danh mục. Ví dụ tài liệu dùng OFF."""
    text = str(value or "").strip().upper()
    return text if text in CATALOG_RETARGETING else "OFF"


def landing_url_error(url: str) -> str | None:
    text = _expose_braces(url)
    if "{" not in text and "}" not in text:
        return None
    names = re.findall(r"\{([A-Za-z0-9_]+)\}", text)
    leftover = re.sub(r"\{[A-Za-z0-9_]+\}", "", text)
    unknown = [name for name in names if name not in URL_TOKEN_NAMES]
    if unknown or "{" in leftover or "}" in leftover:
        label = unknown[0] if unknown else "ngoặc"
        return f"URL trang đích còn biến không hỗ trợ ({label}). Không gửi dấu ngoặc lên TikTok."
    return None


def _fill_url_tokens(value: str, spec: dict, advertiser_id: str) -> str:
    """Điền biến tên trong UTM rồi bỏ token còn sót. Không bao giờ gửi nguyên {token}."""
    from datetime import datetime

    campaign = str((spec.get("campaign") or {}).get("campaign_name") or "")
    group = str((spec.get("adgroup") or {}).get("adgroup_name") or "")
    ad_name = str((spec.get("ad") or {}).get("ad_name") or "")
    text = str(value or "")
    text = (
        text.replace("{campaign_name}", campaign)
        .replace("{adgroup_name}", group)
        .replace("{ad_name}", ad_name)
        .replace("{advertiser_id}", str(advertiser_id))
        .replace("{date}", datetime.now().strftime("%Y-%m-%d"))
        .replace("{index}", "0")
        .replace("{currency}", "VND")
        .replace("{account_name}", campaign or str(advertiser_id))
    )
    return re.sub(r"\{[A-Za-z0-9_]+\}", "", text)


def _utm_pairs(raw: str) -> dict:
    text = (raw or "").strip()
    if not text:
        return {}
    query = text.split("?", 1)[-1]
    allowed = ("utm_source", "utm_medium", "utm_campaign", "utm_content")
    return {key: value for key, value in parse_qsl(query, keep_blank_values=False) if key in allowed and value}


def apply_utm(url: str, ad: dict) -> str:
    if not url:
        return url
    extra = {}
    for key in ("utm_source", "utm_medium", "utm_campaign", "utm_content"):
        if ad.get(key):
            extra[key] = ad[key]
    if not extra:
        return url
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query.update(extra)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def _as_list(value) -> list:
    if value is None or value == "":
        return []
    if isinstance(value, list):
        return [str(item) for item in value if str(item) != ""]
    return [str(value)]


def clean_age_groups(values) -> list[str]:
    """Chỉ giữ enum tuổi v1.3. Giá trị lạ bị bỏ, không được lưu hay gửi."""
    cleaned = []
    for item in _as_list(values):
        token = str(item).strip()
        if token in AGE_GROUPS and token not in cleaned:
            cleaned.append(token)
    return cleaned


def combo_errors(spec: dict) -> list[str]:
    campaign = spec.get("campaign") or {}
    adgroup = spec.get("adgroup") or {}
    objective = campaign.get("objective_type") or ""
    info = OBJECTIVE_MATRIX.get(objective)
    if not info:
        return ["Mục tiêu không thuộc enum objective_type."]
    errors: list[str] = []
    if (spec.get("mode") or "manual") == "smart_plus" and not info["smart_plus"]:
        errors.append("Smart+ không hỗ trợ mục tiêu này. Chỉ APP_PROMOTION, WEB_CONVERSIONS, LEAD_GENERATION.")
    if (spec.get("mode") or "manual") == "smart_plus" and info["endpoint"] != "gmv_max":
        if (adgroup.get("billing_event") or "") not in ("OCPM", "CPC"):
            errors.append("Smart+ chỉ dùng cách tính phí OCPM hoặc CPC.")
    if info["endpoint"] == "gmv_max":
        if campaign.get("shopping_ads_type") not in info["shopping_ads_types"]:
            errors.append("GMV Max cần shopping_ads_type PRODUCT hoặc LIVE.")
        if campaign.get("budget_mode") not in info["budget_modes"]:
            errors.append("GMV Max chỉ dùng ngân sách ngày.")
        return errors
    goal = adgroup.get("optimization_goal") or ""
    rule = info["goals"].get(goal)
    if not rule:
        errors.append("Mục tiêu tối ưu không hợp với mục tiêu chiến dịch.")
    else:
        if adgroup.get("billing_event") not in rule["billing_events"]:
            errors.append("Cách tính phí không hợp với mục tiêu tối ưu.")
        if adgroup.get("bid_type") not in rule["bid_types"]:
            errors.append("Chiến lược giá không hợp với mục tiêu tối ưu.")
    message = _promotion_error(objective, info, campaign, adgroup)
    if message:
        errors.append(message)
    bad_place = [item for item in _as_list(adgroup.get("placements")) if item not in info["placements"]]
    if bad_place:
        errors.append("Vị trí không được hỗ trợ cho mục tiêu này.")
    if campaign.get("budget_mode") not in info["budget_modes"]:
        errors.append("Kiểu ngân sách không hợp với mục tiêu.")
    if adgroup.get("schedule_type") and adgroup.get("schedule_type") not in info["schedule_types"]:
        errors.append("Kiểu lịch không hợp với mục tiêu.")
    if objective == "RF_REACH" and not adgroup.get("schedule_end_time"):
        errors.append("Reach & Frequency cần ngày kết thúc.")
    if info.get("app_promotion_types") and campaign.get("app_promotion_type") not in info["app_promotion_types"]:
        errors.append("Loại quảng bá ứng dụng không hợp lệ.")
    if info.get("sales_destinations") and campaign.get("sales_destination") not in info["sales_destinations"]:
        errors.append("Đích bán hàng không hợp lệ.")
    if info.get("product_sources") and campaign.get("campaign_product_source") not in info["product_sources"]:
        errors.append("Nguồn sản phẩm không hợp lệ.")
    return errors


def _promotion_error(objective: str, info: dict, campaign: dict, adgroup: dict) -> str | None:
    """WEB_CONVERSIONS + APP dùng APP_ANDROID/APP_IOS. Website và WEB_AND_APP dùng WEBSITE."""
    promo = adgroup.get("promotion_type") or ""
    if objective == "WEB_CONVERSIONS":
        dest = campaign.get("sales_destination") or "WEBSITE"
        if dest == "APP":
            if promo not in ("APP_ANDROID", "APP_IOS"):
                return "Nơi quảng bá không hợp với mục tiêu."
        elif promo != "WEBSITE":
            return "Nơi quảng bá không hợp với mục tiêu."
        return None
    allowed = info.get("promotion_types") or []
    if allowed and promo not in allowed:
        return "Nơi quảng bá không hợp với mục tiêu."
    return None


def _nfc(value: str) -> str:
    return unicodedata.normalize("NFC", str(value or ""))


def name_weight(value: str) -> int:
    """Mọi ký tự không phải ASCII tính 2, kể cả chữ Việt có dấu và emoji BMP."""
    return sum(1 if ord(ch) < 128 else 2 for ch in _nfc(value))


def truncate_name(value: str, limit: int) -> str:
    kept: list[str] = []
    used = 0
    for ch in _nfc(value):
        weight = 2 if ord(ch) >= 128 else 1
        if used + weight > limit:
            break
        kept.append(ch)
        used += weight
    return "".join(kept)


NAME_LIMIT = 512
MARKER_RESERVE = 10


def _name_too_long(label: str, value: str) -> str | None:
    if not value:
        return None
    weight = name_weight(value)
    if weight > NAME_LIMIT - MARKER_RESERVE:
        return (
            f"{label} dài {weight} đơn vị, tối đa {NAME_LIMIT - MARKER_RESERVE} "
            "(ký tự có dấu, chữ Hán, Nhật, Hàn và emoji tính 2) vì cần chỗ cho mã đối soát."
        )
    return None


def _mapped_amount(container: dict, field: str = "budget") -> float:
    """Số dương trên spec, hoặc một mức đã khai trong map tiền tệ. Không ghi số đó ra scalar."""
    amount = _num((container or {}).get(field))
    if amount > 0:
        return amount
    key = "budget_by_currency" if field == "budget" else "bid_by_currency"
    mapped = (container or {}).get(key)
    if isinstance(mapped, dict):
        positives = [_num(value) for value in mapped.values() if _num(value) > 0]
        if positives:
            return positives[0]
    return 0.0


def validate(spec: dict) -> list[str]:
    errors: list[str] = list(spec.get("_errors") or [])
    campaign = spec.get("campaign") or {}
    adgroup = spec.get("adgroup") or {}
    ad = spec.get("ad") or {}
    objective = campaign.get("objective_type") or ""
    info = OBJECTIVE_MATRIX.get(objective) or {}
    if not campaign.get("campaign_name"):
        errors.append("Thiếu tên chiến dịch.")
    url_error = landing_url_error(ad.get("landing_page_url") or "")
    if url_error:
        errors.append(url_error)
    for label, value in (
        ("Tên chiến dịch", campaign.get("campaign_name") or ""),
        ("Tên nhóm quảng cáo", adgroup.get("adgroup_name") or ""),
        ("Tên quảng cáo", ad.get("ad_name") or ""),
    ):
        message = _name_too_long(label, value)
        if message:
            errors.append(message)
    errors.extend(combo_errors(spec))
    if info.get("endpoint") == "gmv_max":
        if _mapped_amount(campaign) <= 0:
            errors.append("GMV Max cần ngân sách ngày lớn hơn 0.")
        if not campaign.get("store_id"):
            errors.append("GMV Max cần store_id.")
        if float(campaign.get("roas_bid") or 0) <= 0:
            errors.append("GMV Max cần roas_bid (deep_bid_type VO_MIN_ROAS).")
        if campaign.get("shopping_ads_type") == "LIVE" and not (campaign.get("identity_id") or ad.get("identity_id")):
            errors.append("LIVE GMV Max cần một identity TikTok của Shop.")
        return errors
    if objective == "RF_REACH" and int(adgroup.get("frequency") or 0) < 1:
        errors.append("Reach & Frequency cần frequency (lần / người / 7 ngày).")
    legacy = legacy_sales_destination_error(spec)
    if legacy:
        errors.append(legacy)
    elif objective == "WEB_CONVERSIONS" and (campaign.get("sales_destination") or "") == "WEB_AND_APP" and not (campaign.get("app_id") or adgroup.get("app_id")):
        errors.append("Điểm đến WEB_AND_APP cần app_id.")
    if objective == "APP_PROMOTION" and not (campaign.get("app_id") or adgroup.get("app_id")):
        errors.append("Quảng bá ứng dụng cần app_id.")
    budget_mode = campaign.get("budget_mode")
    if budget_mode not in BUDGET_MODES:
        errors.append("budget_mode không hợp lệ.")
    cbo = bool(campaign.get("budget_optimize_on"))
    if cbo and budget_mode != "BUDGET_MODE_INFINITE" and _mapped_amount(campaign) <= 0:
        errors.append("CBO cần ngân sách chiến dịch lớn hơn 0.")
    if not cbo and _mapped_amount(adgroup) <= 0 and _mapped_amount(campaign) <= 0 and adgroup.get("budget_mode") != "BUDGET_MODE_INFINITE":
        errors.append("ABO cần ngân sách nhóm quảng cáo lớn hơn 0.")
    if not adgroup.get("adgroup_name"):
        errors.append("Thiếu tên nhóm quảng cáo.")
    if adgroup.get("placement_type") == "PLACEMENT_TYPE_NORMAL" and not _as_list(adgroup.get("placements")):
        errors.append("Chọn ít nhất một vị trí khi đặt placement thủ công.")
    if not _as_list(adgroup.get("location_ids")):
        errors.append("Chọn ít nhất một vị trí địa lý.")
    if adgroup.get("bid_type") == "BID_TYPE_CUSTOM":
        goal = adgroup.get("optimization_goal")
        price = float(adgroup.get("conversion_bid_price") or adgroup.get("bid_price") or 0)
        if price <= 0:
            price = _mapped_amount(adgroup, "bid_price")
        if price <= 0:
            errors.append("Giá thầu thủ công cần bid_price hoặc conversion_bid_price.")
        if goal == "CLICK" and adgroup.get("billing_event") != "CPC":
            errors.append("optimization_goal CLICK phải đi với billing_event CPC.")
    requirement = pixel_requirement(
        objective,
        adgroup.get("promotion_target_type"),
        campaign.get("campaign_product_source") or "",
    )
    has_pixel = bool(adgroup.get("pixel_id") or adgroup.get("pixel_match") or any((adgroup.get("pixel_by_account") or {}).values()))
    if requirement == "required" and not has_pixel:
        errors.append("Mục tiêu này cần pixel cho từng tài khoản.")
    goal = str(adgroup.get("optimization_goal") or "")
    event = str(adgroup.get("optimization_event") or "")
    if optimization_event_required(objective, goal, has_pixel):
        allowed = allowed_optimization_events(objective, goal)
        if not event:
            errors.append("Mục tiêu này cần sự kiện tối ưu gắn với pixel.")
        elif allowed and event not in allowed:
            errors.append(f"Sự kiện tối ưu {event} không hợp với mục tiêu này.")
    if str(adgroup.get("custom_conversion_id") or "").strip():
        # QL-28 v1: chuyển đổi tùy chỉnh gắn với MỘT pixel, nên chỉ cho chế độ dùng chung một pixel.
        if adgroup.get("pixel_mode") != "all" or not str(adgroup.get("pixel_id") or "").strip():
            errors.append("Chuyển đổi tùy chỉnh chỉ dùng khi chọn một pixel chung cho mọi tài khoản.")
        if goal != "CONVERT":
            errors.append("Chuyển đổi tùy chỉnh chỉ dùng với mục đích tối ưu Chuyển đổi.")
        if not event:
            errors.append("Chuyển đổi tùy chỉnh cần sự kiện tối ưu khớp sự kiện gốc.")
    if adgroup.get("schedule_type") == "SCHEDULE_START_END" and not adgroup.get("schedule_end_time"):
        errors.append("Lịch có ngày kết thúc cần schedule_end_time.")
    dayparting = adgroup.get("dayparting") or ""
    if dayparting and (len(dayparting) != 336 or any(ch not in "01" for ch in dayparting)):
        errors.append("dayparting phải là chuỗi 336 ký tự 0/1 (48 nửa giờ × 7 ngày).")
    texts = [text.strip() for text in _as_list(ad.get("ad_texts")) if str(text).strip()]
    if not texts:
        errors.append("Cần ít nhất một nội dung quảng cáo (ad_text).")
    if any(len(text) > 100 for text in texts):
        errors.append("Mỗi ad_text tối đa 100 ký tự.")
    if len(texts) > MAX_CREATIVES_PER_ADGROUP:
        errors.append(f"Mỗi nhóm quảng cáo tối đa {MAX_CREATIVES_PER_ADGROUP} nội dung quảng cáo.")
    if info.get("needs_landing") and not ad.get("landing_page_url"):
        errors.append("Cần URL đích.")
    if ad.get("ad_format") == "SINGLE_VIDEO" and not ad.get("video_id"):
        errors.append("Cần chọn hoặc tải lên ít nhất 1 video.")
    if ad.get("ad_format") == "SINGLE_IMAGE" and not ad.get("image_id"):
        errors.append("Thiếu image_id.")
    if ad.get("ad_format") == "SINGLE_IMAGE":
        places = set(_as_list(adgroup.get("placements")))
        if adgroup.get("placement_type") != "PLACEMENT_TYPE_NORMAL" or places != {"PLACEMENT_PANGLE"}:
            errors.append("Ảnh đơn chỉ chạy trên Pangle. Trên TikTok hãy dùng quảng cáo ảnh dạng carousel.")
    if ad.get("ad_format") == "CAROUSEL_ADS":
        count = len([x for x in _as_list(ad.get("image_ids")) if str(x).strip()]) or len([x for x in _as_list(ad.get("carousel_media")) if str(x).strip()])
        if count < 1:
            errors.append("Quảng cáo carousel cần ít nhất 1 ảnh.")
        elif count > 35:
            errors.append("Quảng cáo carousel tối đa 35 ảnh.")
        # Không chọn nhạc = MUSIC_AUTO: bulk.ensure_carousel_music lấy nhạc gợi ý ngay trước khi tạo, không có thì dừng TK đó.
        if str(ad.get("music_id") or "") == MUSIC_UPLOAD and not str(ad.get("music_media") or "").strip():
            errors.append("Đã chọn «Nhạc của tôi» nhưng chưa tải file nhạc MP3.")
        if ad.get("video_id"):
            errors.append("Quảng cáo carousel không gửi kèm video.")
    if ad.get("identity_type") == "AUTH_CODE" and not ad.get("auth_code") and not ad.get("identity_id"):
        errors.append("Spark Ads cần auth_code hoặc identity_id.")
    if ad.get("identity_type") == "CUSTOMIZED_USER" and not ad.get("display_name") and not ad.get("identity_id"):
        errors.append("Danh tính tùy chỉnh cần tên hiển thị hoặc identity_id.")
    return errors


def _request_id(advertiser_id: str, salt: str) -> str:
    # TikTok yêu cầu chuỗi số 64-bit. Dùng hash ổn định trong phạm vi int64 dương.
    import hashlib

    digest = hashlib.sha256(f"{advertiser_id}:{salt}".encode()).hexdigest()
    return str(int(digest[:15], 16))


def build_dayparting(enabled, start_hour, end_hour, days) -> str:
    """336 ký tự 0/1: 7 ngày (thứ Hai = 0) × 48 nửa giờ. Chỉ gửi khi người dùng bật khung giờ."""
    if str(enabled).lower() not in ("1", "on", "true", "yes") and enabled is not True:
        return ""
    try:
        start = int(start_hour)
        end = int(end_hour)
    except (TypeError, ValueError):
        return ""
    start = max(0, min(24, start))
    end = max(0, min(24, end))
    if end <= start:
        return ""
    chosen = set()
    for day in days or []:
        if str(day).isdigit() and 0 <= int(day) <= 6:
            chosen.add(int(day))
    slots = ["0"] * 336
    for day in chosen:
        for hour in range(start, end):
            slots[day * 48 + hour * 2] = "1"
            slots[day * 48 + hour * 2 + 1] = "1"
    return "".join(slots)


def placements_from_ui(value: str) -> tuple[str, list[str]]:
    """tiktok_pangle là TikTok và Pangle cùng lúc. Pangle được phép với REACH, không bắt buộc."""
    if value == "automatic":
        return "PLACEMENT_TYPE_AUTOMATIC", []
    if value == "tiktok_pangle":
        return "PLACEMENT_TYPE_NORMAL", ["PLACEMENT_TIKTOK", "PLACEMENT_PANGLE"]
    return "PLACEMENT_TYPE_NORMAL", ["PLACEMENT_TIKTOK"]


def default_start_time() -> str:
    """Giờ bắt đầu gần hiện tại (UTC), không dùng mốc 2026-01-01 đã qua."""
    from datetime import datetime, timedelta, timezone

    moment = datetime.now(timezone.utc) + timedelta(minutes=10)
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def rf_utc_window(start: str, end: str) -> tuple[str, str]:
    """Đưa ngày lịch VN (UTC+7, không DST) về mốc R&F: 00:00 và 23:59:59 giờ địa phương, biểu diễn UTC.

    Nếu không có ngày, hoặc 00:00 VN của ngày đó đã qua, lấy nửa đêm VN kế tiếp còn ở tương lai.
    """
    from datetime import datetime, timedelta, timezone

    def day(value: str):
        raw = (value or "").strip().replace("T", " ")
        if len(raw) < 10:
            return None
        return datetime.strptime(raw[:10], "%Y-%m-%d")

    now = datetime.now(timezone.utc)
    start_day = day(start)
    if start_day is None:
        vn_now = now.astimezone(timezone(timedelta(hours=7)))
        start_day = datetime(vn_now.year, vn_now.month, vn_now.day) + timedelta(days=1)
    start_utc = (start_day - timedelta(hours=7)).replace(tzinfo=timezone.utc)
    while start_utc <= now:
        start_day = start_day + timedelta(days=1)
        start_utc = (start_day - timedelta(hours=7)).replace(tzinfo=timezone.utc)
    end_day = day(end) or (start_day + timedelta(days=7))
    if end_day < start_day:
        end_day = start_day + timedelta(days=7)
    end_utc = end_day + timedelta(hours=16, minutes=59, seconds=59)
    return start_utc.strftime("%Y-%m-%d %H:%M:%S"), end_utc.strftime("%Y-%m-%d %H:%M:%S")


def payloads(advertiser_id: str, spec: dict, bc_id: str = "", run_key: str = "") -> dict:
    campaign = spec["campaign"]
    adgroup = spec["adgroup"]
    ad = spec["ad"]
    mode = spec.get("mode") or "manual"
    info = OBJECTIVE_MATRIX.get(campaign.get("objective_type") or "") or {}

    def rid(kind: str, name: str) -> str:
        salt = f"{run_key}:{kind}" if run_key else f"{kind}:{name}"
        return _request_id(advertiser_id, salt)

    if info.get("endpoint") == "gmv_max":
        shopping = campaign.get("shopping_ads_type") or "PRODUCT"
        body = {
            "advertiser_id": str(advertiser_id),
            "request_id": rid("gmv", str(campaign.get("campaign_name"))),
            "store_id": str(campaign.get("store_id") or ""),
            "store_authorized_bc_id": str(campaign.get("store_authorized_bc_id") or bc_id or ""),
            "shopping_ads_type": shopping,
            "optimization_goal": "VALUE",
            "deep_bid_type": "VO_MIN_ROAS",
            "roas_bid": float(campaign.get("roas_bid") or 0),
            "budget": float(campaign.get("budget") or 0),
            "schedule_type": "SCHEDULE_FROM_NOW",
            "schedule_start_time": campaign.get("schedule_start_time") or adgroup.get("schedule_start_time") or default_start_time(),
            "campaign_name": campaign.get("campaign_name"),
        }
        if shopping == "PRODUCT":
            # Docs: product_specific_type chỉ hợp lệ khi shopping_ads_type = PRODUCT.
            # ALL không cần item_group_ids. Không nhận CUSTOMIZED_PRODUCTS nếu thiếu item_group_ids.
            body["product_specific_type"] = "ALL"
            body["product_video_specific_type"] = "AUTO_SELECTION"
        identity = campaign.get("identity_id") or ad.get("identity_id")
        if shopping == "LIVE" and identity:
            body["identity_list"] = [{"identity_id": str(identity), "identity_type": ad.get("identity_type") or "TT_USER"}]
        return {"mode": "gmv_max", "path": "/campaign/gmv_max/create/", "campaign": body, "adgroup": {}, "ad": {}}
    if info.get("endpoint") == "rf":
        start_utc, end_utc = rf_utc_window(adgroup.get("schedule_start_time") or "", adgroup.get("schedule_end_time") or "")
        frequency = int(adgroup.get("frequency") or 3)
        schedule = int(adgroup.get("frequency_schedule") or 7)
        budget = float(campaign.get("budget") or adgroup.get("budget") or 0)
        locations = _as_list(adgroup.get("location_ids"))
        estimate = {
            "advertiser_id": str(advertiser_id),
            "objective_type": "RF_REACH",
            "rf_campaign_type": "STANDARD",
            "rf_purchased_type": "FIXED_BUDGET",
            "budget": budget,
            "frequency": frequency,
            "frequency_schedule": schedule,
            "schedule_start_time": start_utc,
            "schedule_end_time": end_utc,
            "audience_info": {"location_ids": locations},
        }
        return {
            "mode": "rf",
            "campaign": {
                "advertiser_id": str(advertiser_id),
                "campaign_name": campaign.get("campaign_name"),
                "objective_type": "RF_REACH",
                "rf_campaign_type": "STANDARD",
                "budget_mode": "BUDGET_MODE_TOTAL",
                "budget": budget,
                "operation_status": campaign.get("operation_status") or "DISABLE",
                "request_id": rid("rf", str(campaign.get("campaign_name"))),
            },
            "estimate": estimate,
            "adgroup": {
                "advertiser_id": str(advertiser_id),
                "adgroup_name": adgroup.get("adgroup_name"),
                "promotion_type": "WEBSITE_OR_DISPLAY",
                "optimization_goal": "REACH",
                "location_ids": locations,
                "rf_purchased_type": "FIXED_BUDGET",
                "budget": budget,
                "schedule_start_time": start_utc,
                "schedule_end_time": end_utc,
                "frequency": frequency,
                "frequency_schedule": schedule,
                "request_id": rid("rf-group", str(adgroup.get("adgroup_name"))),
            },
            "ad": {
                "advertiser_id": str(advertiser_id),
                "creatives": [
                    {
                        "ad_name": ad.get("ad_name") or campaign.get("campaign_name"),
                        "ad_format": ad.get("ad_format") or "SINGLE_VIDEO",
                        "ad_text": (_as_list(ad.get("ad_texts")) or [""])[0],
                        "identity_type": ad.get("identity_type") or "CUSTOMIZED_USER",
                    }
                ],
            },
        }
    utm_ad = dict(ad)
    for utm_key in ("utm_source", "utm_medium", "utm_campaign", "utm_content"):
        if utm_ad.get(utm_key):
            utm_ad[utm_key] = _fill_url_tokens(str(utm_ad[utm_key]), spec, advertiser_id)
    landing_values = {
        "campaign_name": str(campaign.get("campaign_name") or ""),
        "adgroup_name": str(adgroup.get("adgroup_name") or ""),
        "ad_name": str(ad.get("ad_name") or ""),
        "advertiser_id": str(advertiser_id),
        "account_name": str(advertiser_id),
        "date": "",
        "index": "0",
        "currency": "VND",
    }
    from datetime import datetime

    landing_values["date"] = datetime.now().strftime("%Y-%m-%d")
    landing_raw = _strip_url_braces(substitute_url_tokens(ad.get("landing_page_url") or "", landing_values))
    landing = apply_utm(landing_raw, utm_ad)
    texts = [text.strip() for text in _as_list(ad.get("ad_texts")) if str(text).strip()] or [""]
    campaign_body = {
        "advertiser_id": str(advertiser_id),
        "campaign_name": campaign.get("campaign_name"),
        "objective_type": campaign.get("objective_type"),
        "budget_mode": campaign.get("budget_mode"),
        "operation_status": campaign.get("operation_status") or "DISABLE",
        "budget_optimize_on": bool(campaign.get("budget_optimize_on")),
        "request_id": rid("campaign", str(campaign.get("campaign_name"))),
    }
    if campaign_body["budget_mode"] != "BUDGET_MODE_INFINITE":
        campaign_body["budget"] = float(campaign.get("budget") or 0)
    campaign_body["budget_mode"] = cbo_campaign_budget_mode(
        str(campaign_body.get("budget_mode") or ""), bool(campaign_body["budget_optimize_on"]), str(campaign.get("objective_type") or "")
    )
    campaign_body.update(
        campaign_fields_for_objective(
            str(campaign.get("objective_type") or ""),
            str(campaign.get("sales_destination") or ""),
            str(spec.get("mode") or "manual"),
        )
    )
    if campaign.get("objective_type") == "APP_PROMOTION":
        campaign_body["app_promotion_type"] = campaign.get("app_promotion_type") or "APP_INSTALL"
    if campaign.get("objective_type") == "PRODUCT_SALES":
        campaign_body["campaign_product_source"] = campaign.get("campaign_product_source") or "CATALOG"
    targeting = {
        "location_ids": _as_list(adgroup.get("location_ids")),
        "age_groups": clean_age_groups(adgroup.get("age_groups")),
        "gender": adgroup.get("gender") or "GENDER_UNLIMITED",
        "languages": _as_list(adgroup.get("languages")),
        "interest_category_ids": _as_list(adgroup.get("interest_category_ids")),
        "audience_ids": _as_list(adgroup.get("audience_ids")),
        "operating_systems": _as_list(adgroup.get("operating_systems")),
    }
    adgroup_body = {
        "advertiser_id": str(advertiser_id),
        "adgroup_name": adgroup.get("adgroup_name"),
        "placement_type": adgroup.get("placement_type"),
        "placements": _as_list(adgroup.get("placements")),
        "promotion_type": adgroup.get("promotion_type") or "WEBSITE",
        "optimization_goal": adgroup.get("optimization_goal"),
        "billing_event": adgroup.get("billing_event"),
        "bid_type": adgroup.get("bid_type"),
        "schedule_type": adgroup.get("schedule_type"),
        "schedule_start_time": adgroup.get("schedule_start_time") or default_start_time(),
        "operation_status": campaign.get("operation_status") or "DISABLE",
        "targeting_optimization_mode": adgroup.get("targeting_optimization_mode") or "MANUAL",
        "targeting_spec": targeting,
        "location_ids": targeting["location_ids"],
        "age_groups": targeting["age_groups"],
        "gender": targeting["gender"],
        "languages": targeting["languages"],
        "interest_category_ids": targeting["interest_category_ids"],
        "audience_ids": targeting["audience_ids"],
        "operating_systems": targeting["operating_systems"],
        "pacing": adgroup.get("pacing") or "PACING_MODE_SMOOTH",
        "request_id": rid("adgroup", str(adgroup.get("adgroup_name"))),
    }
    if campaign.get("objective_type") == "ENGAGEMENT":
        adgroup_body.pop("promotion_type", None)
    if campaign.get("objective_type") == "RF_REACH":
        adgroup_body["placements"] = ["PLACEMENT_TIKTOK"]
        adgroup_body["placement_type"] = "PLACEMENT_TYPE_NORMAL"
        campaign_body["budget_mode"] = "BUDGET_MODE_TOTAL"
    if adgroup.get("dayparting"):
        adgroup_body["dayparting"] = adgroup["dayparting"]
    if adgroup.get("schedule_end_time"):
        adgroup_body["schedule_end_time"] = adgroup["schedule_end_time"]
    if not campaign.get("budget_optimize_on"):
        adgroup_body["budget_mode"] = adgroup.get("budget_mode") or "BUDGET_MODE_DAY"
        adgroup_body["budget"] = float(adgroup.get("budget") or 0)
    if adgroup.get("bid_type") == "BID_TYPE_CUSTOM":
        if adgroup.get("optimization_goal") == "CLICK":
            adgroup_body["bid_price"] = float(adgroup.get("bid_price") or 0)
        else:
            adgroup_body["conversion_bid_price"] = float(adgroup.get("conversion_bid_price") or adgroup.get("bid_price") or 0)
    if (
        campaign.get("objective_type") == "PRODUCT_SALES"
        and (campaign.get("campaign_product_source") or "") == "CATALOG"
        and adgroup.get("catalog_id")
    ):
        adgroup_body["catalog_id"] = str(adgroup["catalog_id"])
        adgroup_body["product_source"] = "CATALOG"
        # v1.3 Create Catalog Video Shopping Ads, bước tạo ad group
        # (https://business-api.tiktok.com/portal/docs — catalog video shopping / 创建商品库广告):
        # shopping_ads_type = VIDEO, product_source = CATALOG, và catalog_authorized_bc_id
        # khi danh mục thuộc một Business Center. catalog_id không nằm trên /campaign/create/.
        adgroup_body["shopping_ads_type"] = "VIDEO"
        # v1.3 adgroup/create: shopping_ads_retargeting_type là bắt buộc khi shopping_ads_type=VIDEO
        # và product_source=CATALOG. Ví dụ trong tài liệu đặt OFF (đối tượng rộng, không tái tiếp thị).
        adgroup_body["shopping_ads_retargeting_type"] = catalog_retargeting(adgroup.get("shopping_ads_retargeting_type"))
        catalog_bc = str(adgroup.get("catalog_authorized_bc_id") or bc_id or "").strip()
        if catalog_bc:
            adgroup_body["catalog_authorized_bc_id"] = catalog_bc
    if adgroup.get("pixel_id"):
        adgroup_body["pixel_id"] = str(adgroup["pixel_id"])
    objective = str(campaign.get("objective_type") or "")
    goal = str(adgroup.get("optimization_goal") or "")
    if optimization_event_required(objective, goal, _has_pixel(adgroup)) and adgroup.get("optimization_event"):
        adgroup_body["optimization_event"] = adgroup["optimization_event"]
        cc_id = str(adgroup.get("custom_conversion_id") or "").strip()
        if cc_id and goal == "CONVERT" and adgroup_body.get("pixel_id"):
            # v1.3 adgroup/create: hợp lệ khi có pixel_id, goal CONVERT, optimization_event = sự kiện gốc của CC.
            adgroup_body["custom_conversion_id"] = cc_id
    if campaign.get("objective_type") == "WEB_CONVERSIONS":
        dest = campaign.get("sales_destination") or "WEBSITE"
        app_id = str(adgroup.get("app_id") or campaign.get("app_id") or "")
        if dest == "APP":
            # v1.3 adgroup/create: app_id bắt buộc khi sales_destination = APP.
            adgroup_body["promotion_type"] = adgroup.get("promotion_type") or "APP_ANDROID"
            if app_id:
                adgroup_body["app_id"] = app_id
        elif dest == "WEB_AND_APP":
            # v1.3: app_config (tối đa 2) bắt buộc; mỗi phần tử cần app_id. Không gửi app_id ở cấp adgroup.
            entries = []
            for entry in adgroup.get("app_config") or ([{"app_id": app_id}] if app_id else []):
                if isinstance(entry, dict) and entry.get("app_id"):
                    entries.append({"app_id": str(entry["app_id"])})
            if entries:
                adgroup_body["app_config"] = entries[:2]
            adgroup_body.pop("app_id", None)
        else:
            adgroup_body.pop("app_id", None)
    creative = {
        "ad_name": ad.get("ad_name") or campaign.get("campaign_name"),
        "ad_format": ad.get("ad_format") or "SINGLE_VIDEO",
        "identity_type": ad.get("identity_type") or "CUSTOMIZED_USER",
        "ad_text": (texts or [""])[0],
        "call_to_action": ad.get("call_to_action") or "LEARN_MORE",
        "landing_page_url": landing,
        "operation_status": ad.get("operation_status") or "DISABLE",
    }
    if ad.get("identity_id"):
        creative["identity_id"] = str(ad["identity_id"])
    if ad.get("identity_type") == "BC_AUTH_TT" and ad.get("identity_authorized_bc_id"):
        creative["identity_authorized_bc_id"] = str(ad["identity_authorized_bc_id"])
    if ad.get("display_name"):
        creative["display_name"] = ad["display_name"]
    carousel = creative["ad_format"] == "CAROUSEL_ADS"
    if ad.get("video_id") and not carousel:
        creative["video_id"] = ad["video_id"]
    if carousel:
        creative["image_ids"] = [str(x) for x in _as_list(ad.get("image_ids")) if str(x).strip()]
        if ad.get("music_id") and str(ad["music_id"]) not in (MUSIC_AUTO, MUSIC_UPLOAD):
            creative["music_id"] = str(ad["music_id"])
    elif ad.get("image_id"):
        creative["image_ids"] = [ad["image_id"]]
    if ad.get("auth_code"):
        creative["auth_code"] = ad["auth_code"]
    if ad.get("page_id"):
        creative["page_id"] = str(ad["page_id"])
    if (
        campaign.get("objective_type") == "PRODUCT_SALES"
        and (campaign.get("campaign_product_source") or "") == "CATALOG"
        and adgroup.get("catalog_id")
    ):
        creative["catalog_id"] = str(adgroup["catalog_id"])
        creative["product_specific_type"] = ad.get("product_specific_type") or "ALL"
    ad_body = {
        "advertiser_id": str(advertiser_id),
        "creatives": [creative],
        "ad_name": creative["ad_name"],
        "ad_format": creative["ad_format"],
        "ad_text_list": [{"ad_text": text} for text in texts],
        "call_to_action_list": [{"call_to_action": creative["call_to_action"]}],
        "landing_page_url_list": [{"landing_page_url": landing}] if landing else [],
        "creative_list": [
            {
                "creative_info": {
                    "ad_format": creative["ad_format"],
                    "identity_type": creative["identity_type"],
                    "identity_id": creative.get("identity_id", ""),
                    **({"identity_authorized_bc_id": creative["identity_authorized_bc_id"]} if creative.get("identity_authorized_bc_id") else {}),
                    "video_info": {"video_id": ad.get("video_id")} if ad.get("video_id") and not carousel else {},
                    "image_info": (
                        [{"web_uri": str(x)} for x in creative.get("image_ids") or []]
                        if carousel
                        else ([{"web_uri": ad.get("image_id")}] if ad.get("image_id") else [])
                    ),
                    **({"music_info": {"music_id": str(ad["music_id"])}} if carousel and ad.get("music_id") and str(ad["music_id"]) not in (MUSIC_AUTO, MUSIC_UPLOAD) else {}),
                }
            }
        ],
        "operation_status": creative["operation_status"],
        "request_id": rid("ad", str(creative["ad_name"])),
    }
    _drop_empty_lists(adgroup_body)
    if isinstance(adgroup_body.get("targeting_spec"), dict):
        _drop_empty_lists(adgroup_body["targeting_spec"])
    return {"mode": mode, "campaign": campaign_body, "adgroup": adgroup_body, "ad": ad_body}


def pixel_requirement(objective: str, promotion_target_type: str = "", product_source: str = "") -> str:
    """required: thiếu pixel là lỗi. optional: chỉ cảnh báo. hidden: không dùng pixel."""
    if objective == "LEAD_GENERATION" and promotion_target_type == "EXTERNAL_WEBSITE":
        return "required"
    if objective == "PRODUCT_SALES" and product_source in ("STORE", "TIKTOK_SHOP"):
        return "hidden"
    return (OBJECTIVE_MATRIX.get(objective) or {}).get("pixel") or "hidden"


def pixel_links(pixel: dict) -> set[str]:
    links = {str(item) for item in (pixel.get("linked_advertiser_ids") or []) if str(item)}
    if pixel.get("advertiser_id"):
        links.add(str(pixel["advertiser_id"]))
    return links


class PixelList(list):
    """Danh sách pixel kèm chỉ mục TKQC -> pixel, dựng một lần khi cần.

    Trang mapping / wizard gọi pixels_for_account cho từng TKQC; không có chỉ mục thì mỗi lần
    phải duyệt lại mọi pixel (400 TKQC x 200 pixel = hàng trăm nghìn lần dựng tập liên kết, vài giây).
    Chỉ dùng cho danh sách đọc trong một request: sửa pixel bên trong thì tạo PixelList mới.
    """

    _index: dict | None = None

    def by_advertiser(self) -> dict[str, list[dict]]:
        if self._index is None:
            index: dict[str, list[dict]] = {}
            for pixel in self:
                for adv in pixel_links(pixel):
                    index.setdefault(adv, []).append(pixel)
            self._index = index
        return self._index

    def append(self, item):
        self._index = None
        super().append(item)

    def extend(self, items):
        self._index = None
        super().extend(items)

    def insert(self, i, item):
        self._index = None
        super().insert(i, item)

    def remove(self, item):
        self._index = None
        super().remove(item)

    def pop(self, *args):
        self._index = None
        return super().pop(*args)

    def clear(self):
        self._index = None
        super().clear()

    def __setitem__(self, key, value):
        self._index = None
        super().__setitem__(key, value)

    def __delitem__(self, key):
        self._index = None
        super().__delitem__(key)


def pixels_for_account(pixels: list, advertiser_id: str) -> list[dict]:
    adv = str(advertiser_id)
    if isinstance(pixels, PixelList):
        return list(pixels.by_advertiser().get(adv) or [])
    return [pixel for pixel in pixels if adv in pixel_links(pixel)]


def event_code(event: dict) -> str:
    return str(event.get("optimization_event") or event.get("event_type") or event.get("event_code") or "")


def events_for_pixel(objective: str, pixel: dict | None) -> list[dict]:
    if not pixel:
        return []
    allowed = set(OBJECTIVE_EVENTS.get(objective) or [])
    found = []
    for event in pixel.get("events") or []:
        code = event_code(event)
        if code and (not allowed or code in allowed):
            found.append({"code": code, "label": EVENT_LABELS.get(code, code)})
    return found


def match_pixel(account_pixels: list[dict], rule: str) -> dict | None:
    needle = (rule or "").strip().casefold()
    if not needle:
        return None
    for pixel in account_pixels:
        name = str(pixel.get("name") or pixel.get("pixel_name") or "").casefold()
        code = str(pixel.get("pixel_code") or "").casefold()
        if needle in name or needle in code:
            return pixel
    return None


def resolve_pixel_event(spec: dict, account: dict, pixels: list, posted_pixel: str = "", posted_event: str = "") -> tuple[dict | None, str]:
    """Một cách chọn pixel cho xem trước và mọi lần gửi. Không đổi sang pixel khác. Trả (pixel, lỗi)."""
    campaign = (spec or {}).get("campaign") or {}
    adgroup = (spec or {}).get("adgroup") or {}
    requirement = pixel_requirement(
        campaign.get("objective_type") or "",
        adgroup.get("promotion_target_type") or "",
        campaign.get("campaign_product_source") or "",
    )
    if requirement == "hidden":
        return None, ""
    adv = str((account or {}).get("advertiser_id") or "")
    owned = pixels_for_account(pixels, adv)
    owned_ids = {str(item.get("pixel_id") or "") for item in owned}
    posted = str(posted_pixel or "").strip()
    event = str(posted_event or adgroup.get("optimization_event") or "")
    if posted and posted not in owned_ids:
        return None, "Pixel đã chọn không còn thuộc tài khoản này. Đồng bộ lại rồi chọn lại."
    if posted:
        chosen = next(item for item in owned if str(item.get("pixel_id") or "") == posted)
    else:
        chosen = resolve_pixel(spec, account, pixels)
        if not chosen and requirement == "required" and owned:
            chosen = owned[0]
    codes = {event_code(ev) for ev in ((chosen or {}).get("events") or [])}
    if chosen and event and codes and event not in codes:
        return chosen, "Sự kiện tối ưu không thuộc pixel đã chọn."
    return chosen, ""


def resolve_pixel(spec: dict, account: dict, pixels: list) -> dict | None:
    adgroup = spec.get("adgroup") or {}
    adv = str(account.get("advertiser_id"))
    owned = pixels_for_account(pixels, adv)
    by_id = {str(pixel.get("pixel_id")): pixel for pixel in owned}
    chosen = str((adgroup.get("pixel_by_account") or {}).get(adv) or "")
    if chosen and chosen in by_id:
        return by_id[chosen]
    if adgroup.get("pixel_mode") == "all":
        shared = str(adgroup.get("pixel_id") or "")
        if shared and shared in by_id:
            return by_id[shared]
    matched = match_pixel(owned, adgroup.get("pixel_match") or "")
    if matched:
        return matched
    if adgroup.get("pixel_mode") != "all":
        shared = str(adgroup.get("pixel_id") or "")
        if shared and shared in by_id:
            return by_id[shared]
    return None


def _identity_bc(row: dict) -> str:
    direct = str(row.get("identity_authorized_bc_id") or "").strip()
    if direct:
        return direct
    raw = row.get("raw_json")
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = {}
        if isinstance(parsed, dict):
            return str(parsed.get("identity_authorized_bc_id") or "").strip()
    return ""


def spec_for_account(spec: dict, account: dict, override_budget=None) -> tuple[dict, str]:
    """Bản sao theo tiền tệ của tài khoản. Không mượn số VND và không điền mặc định."""
    out = copy.deepcopy(spec or {})
    campaign = out.setdefault("campaign", {})
    adgroup = out.setdefault("adgroup", {})
    currency = str((account or {}).get("currency") or "").strip().upper()
    budget_map = campaign.get("budget_by_currency")
    has_map = isinstance(budget_map, dict) and bool(budget_map)
    error = ""
    if has_map:
        raw = budget_map.get(currency) if currency else None
        amount = _num(raw) if raw not in (None, "") else 0.0
        if not currency or amount <= 0:
            error = f"Mẫu chưa có ngân sách {currency or 'này'}."
        else:
            campaign["budget"] = amount
            adgroup["budget"] = amount
    elif currency and currency != "VND":
        error = f"Mẫu chưa có ngân sách {currency}."
    if override_budget not in (None, "") and not error:
        try:
            posted = float(override_budget)
        except (TypeError, ValueError):
            posted = None
        if posted is not None and posted > 0:
            if campaign.get("budget_optimize_on"):
                campaign["budget"] = posted
            else:
                adgroup["budget"] = posted
    if error:
        campaign["budget"] = 0
        adgroup["budget"] = 0
    bid_map = adgroup.get("bid_by_currency")
    if isinstance(bid_map, dict) and currency:
        if currency in bid_map:
            price = _num(bid_map.get(currency))
            adgroup["bid_price"] = price
            adgroup["conversion_bid_price"] = price
        elif currency != "VND":
            adgroup["bid_price"] = 0
            adgroup["conversion_bid_price"] = 0
    return out, error


IDENTITY_STATUS_TEXT = {
    "NO_VALID_BIND_ACCOUNT": "kênh không còn liên kết hợp lệ với TKQC",
    "SCOPE_UNAVAILABLE": "kênh chưa cấp đủ quyền cho quảng cáo",
    "IS_PRIVATE_ACCOUNT": "kênh TikTok đang để riêng tư",
    "NOT_BUSINESS_ACCOUNT": "kênh không phải tài khoản doanh nghiệp (Business Account)",
}


def identity_problem(row: dict) -> str:
    """Câu lỗi khi kênh TT_USER/BC_AUTH_TT không đăng được quảng cáo mới; rỗng khi dùng được (hoặc chưa rõ)."""
    if str(row.get("identity_type") or "") not in PUSH_IDENTITY_TYPES:
        return ""
    name = str(row.get("display_name") or row.get("identity_id") or "")
    status = str(row.get("available_status") or "").strip().upper()
    if status and status != "AVAILABLE":
        reason = IDENTITY_STATUS_TEXT.get(status, f"trạng thái {status}")
        return (f"Kênh «{name}» không dùng được để chạy quảng cáo: {reason}. "
                "Chọn kênh khác, hoặc cấp lại quyền cho kênh trên TikTok Ads Manager rồi bấm Làm mới.")
    flag = row.get("can_push_video")
    if flag is False or str(flag).lower() in ("0", "false"):
        return (f"Kênh «{name}» chưa cho phép đăng video/ảnh quảng cáo (TikTok báo can_push_video = false). "
                "Chọn kênh khác, hoặc liên kết lại kênh với quyền đăng bài rồi bấm Làm mới.")
    return ""


def resolve_identity(spec: dict, account: dict, identities: list, posted=None):
    """Identity của đúng tài khoản. Trả dict hoặc câu lỗi."""
    ad = (spec or {}).get("ad") or {}
    adv = str((account or {}).get("advertiser_id") or "")
    owned = [
        row for row in identities or []
        if str(row.get("advertiser_id") or "") == adv and str(row.get("identity_type") or "") in SPARK_IDENTITY_TYPES
    ]
    # Carousel «đẩy» bài ảnh mới (image_ids + music_id), TikTok chỉ cho TT_USER hoặc BC_AUTH_TT làm việc này. AUTH_CODE là danh tính «kéo» bài có sẵn bằng mã ủy quyền;
    # dùng nó với ảnh/video mới thì TikTok báo «The selected TikTok post doesn't match your identity».
    carousel = str(ad.get("ad_format") or "") == "CAROUSEL_ADS"

    def _can_push(row) -> bool:
        # Phản hồi 28/11: TikTok trả «Submission failed» khi kênh TT_USER/BC_AUTH_TT không còn quyền đăng bài
        # (can_push_video=false hoặc available_status khác AVAILABLE). App luôn đăng ảnh/video mới nên kiểm cả video.
        if str(row.get("identity_type") or "") in PUSH_IDENTITY_TYPES:
            return not identity_problem(row)
        # AUTH_CODE: video giữ hành vi cũ đã chạy thật; carousel (ảnh mới) thì không được.
        return not carousel

    if posted:
        parts = str(posted).split("|")
        kind = parts[0].strip() if parts else ""
        identity_id = parts[1].strip() if len(parts) > 1 else ""
        posted_bc = parts[2].strip() if len(parts) > 2 else ""
        match = next(
            (row for row in owned if str(row.get("identity_type") or "") == kind and str(row.get("identity_id") or "") == identity_id),
            None,
        )
        if not match or not identity_id:
            return "Identity không thuộc tài khoản này."
        if not _can_push(match):
            # Kênh đã chọn không đăng được (AUTH_CODE với carousel, hoặc kênh mất quyền đăng). Có kênh khác dùng được
            # thì dùng kênh đó (ưu tiên kênh liên kết); không có mới báo lỗi, trước khi tạo chiến dịch.
            usable = sorted((row for row in owned if _can_push(row)),
                            key=lambda row: 0 if str(row.get("identity_type") or "") in PUSH_IDENTITY_TYPES else 1)
            fallback = usable[0] if usable else None
            if fallback is None:
                problem = identity_problem(match)
                if problem:
                    return problem
                return ("Tài khoản TikTok đã chọn chỉ là mã ủy quyền bài đăng (AUTH_CODE), không đăng được carousel ảnh mới. "
                        "Hãy liên kết tài khoản TikTok với TKQC hoặc Business Center.")
            return {
                "identity_type": str(fallback.get("identity_type") or ""),
                "identity_id": str(fallback.get("identity_id") or ""),
                "identity_authorized_bc_id": _identity_bc(fallback),
            }
        return {
            "identity_type": kind,
            "identity_id": identity_id,
            "identity_authorized_bc_id": _identity_bc(match) or posted_bc,
        }
    if str(ad.get("identity_type") or "") == "CUSTOMIZED_USER":
        if not any(str(row.get("advertiser_id") or "") == adv for row in identities or []):
            return "Tài khoản chưa có danh tính quảng cáo. Không gửi request."
        return {
            "identity_type": "CUSTOMIZED_USER",
            "identity_id": str(ad.get("identity_id") or ""),
            "identity_authorized_bc_id": "",
        }
    if not owned:
        return "Không có tài khoản TikTok"
    pushable = [row for row in owned if _can_push(row)]
    if not pushable:
        problems = [identity_problem(row) for row in owned if identity_problem(row)]
        if problems:
            return problems[0]
        return ("Carousel ảnh cần tài khoản TikTok liên kết (TT_USER/BC_AUTH_TT); TKQC này chỉ có mã ủy quyền "
                "bài đăng (AUTH_CODE). Liên kết tài khoản TikTok với TKQC hoặc Business Center rồi đồng bộ lại.")
    # Tự chọn: ưu tiên tài khoản TikTok liên kết (TT_USER/BC_AUTH_TT) hơn mã ủy quyền AUTH_CODE
    # (AUTH_CODE có thể là bài của tài khoản đã xoá). Chỉ còn AUTH_CODE thì video vẫn dùng như cũ.
    pushable.sort(key=lambda row: 0 if str(row.get("identity_type") or "") in PUSH_IDENTITY_TYPES else 1)
    first = pushable[0]
    return {
        "identity_type": str(first.get("identity_type") or ""),
        "identity_id": str(first.get("identity_id") or ""),
        "identity_authorized_bc_id": _identity_bc(first),
    }


def precheck_row(spec: dict, account: dict, pixels: list, identities: list) -> dict:
    """Lỗi chặn dòng. Cảnh báo vẫn cho chạy. Thiếu identity TikTok là lỗi."""
    errors: list[str] = []
    warnings: list[str] = []
    legacy = legacy_sales_destination_error(spec)
    if legacy:
        errors.append(legacy)
    resolved, budget_error = spec_for_account(spec, account)
    if budget_error:
        errors.append(budget_error)
    spec = resolved
    ad = spec.get("ad") or {}
    campaign = spec.get("campaign") or {}
    ident = resolve_identity(spec, account, identities)
    if isinstance(ident, str):
        errors.append(ident)
        if ident == "Không có tài khoản TikTok" and not any(str(row.get("advertiser_id")) == str(account.get("advertiser_id")) for row in identities):
            errors.append("Tài khoản chưa có danh tính quảng cáo. Không gửi request.")
    requirement = pixel_requirement(
        campaign.get("objective_type") or "",
        (spec.get("adgroup") or {}).get("promotion_target_type") or "",
        campaign.get("campaign_product_source") or "",
    )
    resolved = resolve_pixel(spec, account, pixels)
    if requirement == "required" and not resolved:
        owned = pixels_for_account(pixels, str(account.get("advertiser_id")))
        if owned:
            resolved = owned[0]
    if requirement == "required" and not resolved:
        template_pixel = str((spec.get("adgroup") or {}).get("pixel_id") or "")
        named = next((item for item in pixels if str(item.get("pixel_id") or "") == template_pixel), None)
        if template_pixel:
            label = (named or {}).get("name") or (named or {}).get("pixel_name") or template_pixel
            errors.append(f"pixel của mẫu ({label}) không thuộc TK này")
        else:
            errors.append("Tài khoản không có pixel hợp lệ.")
    elif requirement == "optional" and not resolved:
        warnings.append("Không gắn pixel (tùy chọn).")
    _pixel, event_error = resolve_pixel_event(spec, account, pixels)
    if event_error and event_error not in errors:
        errors.append(event_error)
    currency = str(account.get("currency") or "").strip().upper()
    adgroup = spec.get("adgroup") or {}
    if adgroup.get("bid_type") == "BID_TYPE_CUSTOM" and currency:
        price = float(adgroup.get("bid_price") or adgroup.get("conversion_bid_price") or 0)
        if price <= 0:
            errors.append(f"Mẫu chưa có giá thầu {currency}.")
    level = campaign if campaign.get("budget_optimize_on") else adgroup
    budget = float(level.get("budget") or 0) if not budget_error else 0
    minimum = CURRENCY_DAILY_MIN.get(currency)
    if minimum and budget and budget < minimum:
        warnings.append(f"Ngân sách {budget:,.0f} {currency} < tối thiểu {minimum:,.0f} {currency}/ngày.")
    return {"errors": errors, "warnings": warnings}


class TemplateData:
    """Mẫu chiến dịch dạng attribute để template UX đọc t.field."""

    def __init__(self, data: dict | None = None):
        base = {
            "mode": "smart_plus",
            "status": "DISABLE",
            "objective": "WEB_CONVERSIONS",
            "campaign_name": "{account_name} {date}",
            "adgroup_name": "{campaign_name}",
            "ad_name": "{campaign_name}",
            "budget_level": "campaign",
            "budget_type": "daily",
            "bid_type": "lowest",
            "budgets": {"VND": 200000, "USD": 50, "GBP": 50, "EUR": 0},
            "bid_amounts": {"VND": 0, "USD": 0, "GBP": 0, "EUR": 0},
            "placement": "tiktok",
            "locations": "VN",
            "languages": "vi",
            "age_groups": ["AGE_18_24", "AGE_25_34"],
            "gender": "GENDER_UNLIMITED",
            "smart_targeting": "AUTO",
            "schedule_type": "continuous",
            "start_time": "",
            "end_time": "",
            "dayparting_enabled": False,
            "daypart_from": "9",
            "daypart_to": "23",
            "daypart_days": [0, 1, 2, 3, 4],
            "optimization_event": "COMPLETE_PAYMENT",
            "pixel_match": "",
            "pixel_mode": "single",
            "pixel_id": "",
            "pixel_map": {},
            "identity_mode": "tiktok",
            "dark_post": "ON",
            "custom_display_name": "",
            "custom_identity_id": "",
            "interest_ids": [],
            "custom_avatar_media": None,
            "videos": [],
            "cover_media": None,
            "ad_texts": [""],
            "cta": "SHOP_NOW",
            "cta_language": "vi",
            "landing_url": "https://example.com",
            "utm": "utm_source=tiktok&utm_medium=paid&utm_campaign={campaign_name}",
            "app_id": "",
            "lead_form_id": "",
            "product_source": "CATALOG",
            "sales_destination": "WEBSITE",
            "app_promotion_type": "APP_INSTALL",
            "lead_destination": "INSTANT_FORM",
            "shopping_ads_type": "PRODUCT",
            "optimization_goal": "",
            "billing_event": "",
            "promotion_type": "",
            "roas_bid": "",
            "video_id": "",
            "identity_id": "",
            "custom_conversion_id": "",
            "ad_format": "SINGLE_VIDEO",
            "carousel_media": [],
            "music_id": "",
            "music_media": "",
            "deep_bid_type": "VO_MIN_ROAS",
            "product_specific_type": "ALL",
            "catalog_id": "",
            "catalog_authorized_bc_id": "",
            "store_id": "",
            "location_ids": [],
            "explicit_fields": [],
            "frequency_cap": 3,
        }
        if data:
            base.update(data)
        self.__dict__.update(base)
        self._source_keys = set((data or {}).keys())

    def as_dict(self) -> dict:
        data = dict(self.__dict__)
        data.pop("_source_keys", None)
        return data


def objectives_for_ui() -> list[dict]:
    icons = {
        "REACH": "reach",
        "RF_REACH": "frequency",
        "TRAFFIC": "traffic",
        "VIDEO_VIEWS": "video",
        "ENGAGEMENT": "community",
        "APP_PROMOTION": "app",
        "LEAD_GENERATION": "lead",
        "WEB_CONVERSIONS": "web",
        "PRODUCT_SALES": "cart",
        "GMV_MAX": "gmv",
    }
    groups = []
    for key, label, items in OBJECTIVE_GROUPS:
        groups.append(
            {
                "key": key,
                "label": label,
                "items": [
                    {
                        "key": item,
                        "label": OBJECTIVE_MATRIX[item]["label"],
                        "desc": OBJECTIVE_MATRIX[item]["description"],
                        "smart_plus": bool(OBJECTIVE_MATRIX[item]["smart_plus"]),
                        "icon": icons[item],
                    }
                    for item in items
                ],
            }
        )
    return groups


def _num(value, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number or number in (float("inf"), float("-inf")):
        return default
    return number


def _api_time(value: str) -> str:
    raw = (value or "").strip().replace("T", " ")
    if len(raw) == 16:
        raw += ":00"
    return raw


def template_to_spec(template) -> dict:
    """Một đường duy nhất từ mẫu UX sang spec builder.validate / payloads."""
    if isinstance(template, dict):
        data = dict(template)
        provided = set(template.keys())
    elif hasattr(template, "as_dict"):
        data = template.as_dict()
        provided = set(getattr(template, "_source_keys", data.keys()))
    else:
        data = dict(template)
        provided = set(data.keys())
    objective = data.get("objective") or "WEB_CONVERSIONS"
    info = OBJECTIVE_MATRIX.get(objective) or {}
    source = data.get("product_source") or "CATALOG"
    if source == "TIKTOK_SHOP":
        source = "STORE"
    spec = empty_spec()
    spec["mode"] = "smart_plus" if data.get("mode") == "smart_plus" else "manual"
    campaign = spec["campaign"]
    campaign["objective_type"] = objective
    campaign["campaign_name"] = data.get("campaign_name") or "Chien dich"
    campaign["budget_optimize_on"] = data.get("budget_level") != "adgroup"
    campaign["budget_mode"] = "BUDGET_MODE_TOTAL" if data.get("budget_type") == "lifetime" else "BUDGET_MODE_DAY"
    if "budgets" not in provided:
        budget_map = {cur: 0.0 for cur in CURRENCIES}
    else:
        budgets = data.get("budgets") or {}
        budget_map = {cur: _num(budgets.get(cur)) for cur in CURRENCIES if cur in budgets}
    if budget_map:
        campaign["budget_by_currency"] = budget_map
    campaign["budget"] = 0
    campaign["operation_status"] = data.get("status") or "DISABLE"
    campaign["sales_destination"] = data.get("sales_destination") or "WEBSITE"
    campaign["app_promotion_type"] = data.get("app_promotion_type") or "APP_INSTALL"
    campaign["app_id"] = data.get("app_id") or ""
    campaign["campaign_product_source"] = source
    campaign["store_id"] = data.get("store_id") or ""
    campaign["shopping_ads_type"] = data.get("shopping_ads_type") or "PRODUCT"
    campaign["roas_bid"] = _num(data.get("roas_bid"))
    campaign["deep_bid_type"] = data.get("deep_bid_type") or "VO_MIN_ROAS"
    campaign["product_specific_type"] = data.get("product_specific_type") or "ALL"
    adgroup = spec["adgroup"]
    place_type, places = placements_from_ui(data.get("placement") or "tiktok")
    adgroup["placement_type"] = place_type
    adgroup["placements"] = places or ["PLACEMENT_TIKTOK"]
    goals = info.get("goals") or {}
    goal = data.get("optimization_goal") or ""
    if goal not in goals and goals:
        goal = next(iter(goals))
    billing = data.get("billing_event") or ""
    if goals.get(goal) and billing not in goals[goal]["billing_events"]:
        billing = goals[goal]["billing_events"][0]
    adgroup["optimization_goal"] = goal
    adgroup["billing_event"] = billing
    bid = data.get("bid_type") or "lowest"
    adgroup["bid_type"] = "BID_TYPE_CUSTOM" if bid in ("cost_cap", "BID_TYPE_CUSTOM") else "BID_TYPE_NO_BID"
    if goal == "VALUE":
        adgroup["bid_type"] = "BID_TYPE_NO_BID"
    bid_amounts = data.get("bid_amounts") or {}
    bid_map = {cur: _num(bid_amounts.get(cur)) for cur in CURRENCIES if cur in bid_amounts}
    if bid_map:
        adgroup["bid_by_currency"] = bid_map
    price = _num(bid_map.get("VND")) if bid_map else _num(bid_amounts.get("VND"))
    adgroup["bid_price"] = price
    adgroup["conversion_bid_price"] = price
    promo = data.get("promotion_type") or ""
    promos = info.get("promotion_types") or []
    if objective == "RF_REACH":
        promo = "WEBSITE_OR_DISPLAY"
        adgroup["placements"] = ["PLACEMENT_TIKTOK"]
        adgroup["placement_type"] = "PLACEMENT_TYPE_NORMAL"
        adgroup["bid_type"] = "BID_TYPE_CUSTOM"
        adgroup["optimization_goal"] = "REACH"
        adgroup["billing_event"] = "CPM"
        adgroup["schedule_type"] = "SCHEDULE_START_END"
        adgroup["frequency"] = int(_num(data.get("frequency_cap"), 3) or 3)
        adgroup["frequency_schedule"] = 7
        campaign["budget_mode"] = "BUDGET_MODE_TOTAL"
        campaign["rf_campaign_type"] = "STANDARD"
    elif objective == "ENGAGEMENT":
        promo = ""
    elif objective == "APP_PROMOTION":
        promo = promo or "APP_ANDROID"
    elif objective == "LEAD_GENERATION":
        promo = "LEAD_GENERATION"
        dest = data.get("lead_destination") or "INSTANT_FORM"
        adgroup["promotion_target_type"] = "EXTERNAL_WEBSITE" if dest == "EXTERNAL_WEBSITE" else "INSTANT_PAGE"
    elif objective == "WEB_CONVERSIONS" and campaign["sales_destination"] in ("APP", "WEB_AND_APP"):
        posted = data.get("promotion_type") or ""
        if campaign["sales_destination"] == "APP":
            promo = posted if posted in ("APP_ANDROID", "APP_IOS") else "APP_ANDROID"
        else:
            promo = "WEBSITE"
        adgroup["app_id"] = data.get("app_id") or campaign.get("app_id") or ""
        if campaign["sales_destination"] == "WEB_AND_APP" and adgroup["app_id"]:
            adgroup["app_config"] = [{"app_id": adgroup["app_id"]}]
    elif objective == "WEB_CONVERSIONS":
        campaign["app_id"] = ""
        adgroup["app_id"] = ""
        promo = "WEBSITE"
    elif promos and promo not in promos:
        promo = promos[0]
    elif not promo and promos:
        promo = promos[0]
    adgroup["promotion_type"] = promo
    adgroup["adgroup_name"] = data.get("adgroup_name") or "Nhom"
    adgroup["budget_mode"] = campaign["budget_mode"]
    adgroup["budget"] = 0
    if objective != "RF_REACH":
        adgroup["schedule_type"] = "SCHEDULE_START_END" if data.get("schedule_type") == "range" else "SCHEDULE_FROM_NOW"
    adgroup["schedule_start_time"] = _api_time(data.get("start_time") or "") or default_start_time()
    adgroup["schedule_end_time"] = _api_time(data.get("end_time") or "")
    adgroup["pixel_mode"] = "all" if data.get("pixel_mode") == "single" else "per_account"
    adgroup["pixel_id"] = data.get("pixel_id") or ""
    adgroup["pixel_by_account"] = data.get("pixel_map") or {}
    adgroup["pixel_match"] = data.get("pixel_match") or ""
    adgroup["optimization_event"] = data.get("optimization_event") or ""
    adgroup["custom_conversion_id"] = str(data.get("custom_conversion_id") or "").strip()
    raw_locations = str(data.get("locations") or "VN")
    codes = []
    for piece in raw_locations.replace(";", ",").split(","):
        code = piece.strip().upper()
        if code and code not in codes:
            codes.append(code)
    adgroup["location_code"] = (codes or ["VN"])[0]
    adgroup["location_codes"] = codes or ["VN"]
    if "location_ids" in {str(item) for item in (data.get("explicit_fields") or [])}:
        explicit_locations = [str(item).strip() for item in _as_list(data.get("location_ids")) if str(item).strip()]
        if explicit_locations:
            adgroup["location_ids"] = explicit_locations
    explicit = {str(item) for item in (data.get("explicit_fields") or [])}
    if "languages" in explicit:
        languages = [str(item).strip() for item in _as_list(data.get("languages")) if str(item).strip()]
        if isinstance(data.get("languages"), str):
            languages = [part.strip() for part in data["languages"].replace(";", ",").split(",") if part.strip()]
        if languages:
            adgroup["languages"] = languages
    if "age_groups" in explicit:
        ages = [str(item) for item in _as_list(data.get("age_groups")) if str(item) in AGE_GROUPS]
        if ages:
            adgroup["age_groups"] = ages
    if "gender" in explicit and str(data.get("gender") or "") in GENDERS:
        adgroup["gender"] = str(data.get("gender"))
    if "dayparting" in explicit:
        daypart = build_dayparting(
            data.get("dayparting_enabled"),
            data.get("daypart_from"),
            data.get("daypart_to"),
            data.get("daypart_days"),
        )
        if daypart:
            adgroup["dayparting"] = daypart
    raw_interests = data.get("interest_ids") or []
    if isinstance(raw_interests, str):
        raw_interests = [part.strip() for part in raw_interests.replace(";", ",").split(",") if part.strip()]
    interests = [str(item).strip() for item in raw_interests if str(item).strip()]
    if interests:
        adgroup["interest_category_ids"] = interests
    if str(adgroup.get("optimization_goal") or "") in GOALS_WITHOUT_EVENT:
        adgroup["optimization_event"] = ""
        adgroup["custom_conversion_id"] = ""
    ad = spec["ad"]
    ad["ad_name"] = data.get("ad_name") or campaign["campaign_name"]
    ad["ad_texts"] = [text for text in (data.get("ad_texts") or []) if str(text).strip()] or ["Quang cao"]
    ad["landing_page_url"] = data.get("landing_url") or ""
    explicit = {str(item) for item in (data.get("explicit_fields") or [])}
    if "cta" in explicit and str(data.get("cta") or "").strip() in CTA_VALUES and objective != "GMV_MAX":
        ad["call_to_action"] = str(data.get("cta")).strip()
    if "utm" in explicit:
        for key, value in _utm_pairs(data.get("utm") or "").items():
            ad[key] = value
    if "lead_form_id" in explicit and objective == "LEAD_GENERATION" and (data.get("lead_destination") or "INSTANT_FORM") != "EXTERNAL_WEBSITE":
        form_id = str(data.get("lead_form_id") or "").strip()
        if form_id:
            ad["page_id"] = form_id
    if "catalog_id" in explicit and objective == "PRODUCT_SALES" and source == "CATALOG":
        catalog_id = str(data.get("catalog_id") or "").strip()
        if catalog_id:
            adgroup["catalog_id"] = catalog_id
            adgroup["shopping_ads_type"] = "VIDEO"
            adgroup["shopping_ads_retargeting_type"] = catalog_retargeting(data.get("shopping_ads_retargeting_type"))
            catalog_bc = str(data.get("catalog_authorized_bc_id") or "").strip()
            if catalog_bc:
                adgroup["catalog_authorized_bc_id"] = catalog_bc
    ad["dark_post"] = data.get("dark_post") == "ON"
    videos = [str(item) for item in (data.get("videos") or []) if str(item).strip()]
    ad["media_id"] = videos[0] if videos and videos[0].isdigit() else ""
    ad["video_id"] = data.get("video_id") or (videos[0] if videos else "")
    if data.get("cover_media"):
        ad["cover_media"] = str(data["cover_media"])
    # QL-28 B: quảng cáo ảnh = carousel (ảnh + nhạc), chạy được cả thủ công lẫn Smart+ (user chốt B1).
    if str(data.get("ad_format") or "") == "CAROUSEL_ADS":
        ad["ad_format"] = "CAROUSEL_ADS"
        ad["carousel_media"] = [str(item) for item in (data.get("carousel_media") or []) if str(item).strip()]
        ad["image_ids"] = [str(item) for item in (data.get("image_ids") or []) if str(item).strip()]
        ad["music_id"] = str(data.get("music_id") or "").strip()
        ad["music_media"] = str(data.get("music_media") or "").strip() if ad["music_id"] == MUSIC_UPLOAD else ""
        ad["media_id"] = ""
        ad["video_id"] = ""
        ad.pop("cover_media", None)
    ad["operation_status"] = data.get("status") or campaign.get("operation_status") or "DISABLE"
    if data.get("identity_mode") == "custom":
        ad["identity_type"] = "CUSTOMIZED_USER"
        ad["identity_id"] = data.get("custom_identity_id") or data.get("identity_id") or ""
        ad["display_name"] = data.get("custom_display_name") or "AdFlow"
    else:
        ad["identity_type"] = "TT_USER"
        ad["identity_id"] = data.get("identity_id") or ""
        ad["display_name"] = data.get("custom_display_name") or "AdFlow"
    if objective == "GMV_MAX":
        campaign["budget_mode"] = "BUDGET_MODE_DAY"
        campaign["deep_bid_type"] = "VO_MIN_ROAS"
        adgroup["optimization_goal"] = "VALUE"
        if (campaign.get("shopping_ads_type") or "PRODUCT") == "PRODUCT":
            campaign["product_specific_type"] = "ALL"
        else:
            campaign["product_specific_type"] = ""
        if data.get("identity_id"):
            campaign["identity_id"] = data["identity_id"]
            ad["identity_id"] = data["identity_id"]
    return spec


def form_to_template(form) -> TemplateData:
    data = TemplateData().as_dict()
    data["mode"] = form.get("mode") or data["mode"]
    data["status"] = form.get("status") or data["status"]
    data["objective"] = form.get("objective") or data["objective"]
    for key in (
        "campaign_name",
        "adgroup_name",
        "ad_name",
        "budget_level",
        "budget_type",
        "bid_type",
        "placement",
        "locations",
        "languages",
        "gender",
        "smart_targeting",
        "schedule_type",
        "start_time",
        "end_time",
        "daypart_from",
        "daypart_to",
        "optimization_event",
        "custom_conversion_id",
        "pixel_match",
        "pixel_mode",
        "pixel_id",
        "identity_mode",
        "dark_post",
        "custom_display_name",
        "custom_identity_id",
        "interest_ids",
        "cta",
        "cta_language",
        "landing_url",
        "utm",
        "app_id",
        "lead_form_id",
        "product_source",
        "catalog_id",
        "catalog_authorized_bc_id",
        "store_id",
        "optimization_goal",
        "billing_event",
        "promotion_type",
        "sales_destination",
        "app_promotion_type",
        "lead_destination",
        "shopping_ads_type",
        "shopping_ads_retargeting_type",
        "roas_bid",
        "video_id",
        "identity_id",
        "deep_bid_type",
        "product_specific_type",
    ):
        if key in form:
            data[key] = form.get(key) or ""
    if hasattr(form, "getlist"):
        picked = [item for item in form.getlist("interest_ids") if str(item).strip()]
        data["interest_ids"] = picked
        data["location_ids"] = [item for item in form.getlist("location_ids") if str(item).strip()]
    if data.get("product_source") == "TIKTOK_SHOP":
        data["product_source"] = "STORE"
    if data.get("objective") == "GMV_MAX":
        data["deep_bid_type"] = "VO_MIN_ROAS"
        data["optimization_goal"] = "VALUE"
        if (data.get("shopping_ads_type") or "PRODUCT") == "PRODUCT":
            data["product_specific_type"] = "ALL"
        else:
            data["product_specific_type"] = ""
    if data["pixel_mode"] not in ("single", "per_account"):
        data["pixel_mode"] = "single"
    try:
        data["frequency_cap"] = int(form.get("frequency_cap") or data["frequency_cap"] or 3)
    except (TypeError, ValueError):
        data["frequency_cap"] = 3
    data["dayparting_enabled"] = form.get("dayparting_enabled") in ("1", "on", "true")
    if hasattr(form, "getlist"):
        if "age_groups" in form or form.getlist("age_groups"):
            data["age_groups"] = clean_age_groups(form.getlist("age_groups"))
    elif "age_groups" in form:
        data["age_groups"] = clean_age_groups(form.get("age_groups"))
    data["daypart_days"] = [int(item) for item in (form.getlist("daypart_days") if hasattr(form, "getlist") else _as_list(form.get("daypart_days"))) if str(item).isdigit()]
    texts = form.get("ad_texts") or ""
    data["ad_texts"] = [line for line in str(texts).splitlines() if line.strip()] or [""]
    data["budgets"] = {cur: _num(form.get(f"budget_{cur}")) for cur in CURRENCIES}
    data["bid_amounts"] = {cur: _num(form.get(f"bid_{cur}")) for cur in CURRENCIES}
    pixel_map = {}
    items = form.items() if hasattr(form, "items") else []
    for key, value in items:
        if str(key).startswith("pixel_map[") and str(key).endswith("]") and value:
            pixel_map[str(key)[10:-1]] = value
    data["pixel_map"] = pixel_map
    data["ad_format"] = "CAROUSEL_ADS" if form.get("ad_format") == "CAROUSEL_ADS" else "SINGLE_VIDEO"
    raw_media = form.getlist("carousel_media") if hasattr(form, "getlist") else _as_list(form.get("carousel_media"))
    data["carousel_media"] = [str(item) for item in raw_media if str(item).strip()][:35]
    data["music_id"] = str(form.get("music_id") or "").strip()
    data["music_media"] = str(form.get("music_media") or "").strip()
    drop_unused_optimization_event(data)
    data["explicit_fields"] = _explicit_template_fields(form, data)
    return TemplateData(data)


_SILENT_TEMPLATE_DEFAULTS = {
    "utm": "utm_source=tiktok&utm_medium=paid&utm_campaign={campaign_name}",
    "languages": "vi",
    "gender": "GENDER_UNLIMITED",
    "lead_form_id": "",
    "catalog_id": "",
    "catalog_authorized_bc_id": "",
    "cta_language": "vi",
    "smart_targeting": "AUTO",
}


def _explicit_template_fields(form, data: dict) -> list[str]:
    """Chỉ đánh dấu trường người dùng đổi khỏi mặc định cũ. Mặc định không được đổi payload."""
    explicit = {str(item) for item in (data.get("explicit_fields") or [])}
    if "cta" in form and str(form.get("cta") or "").strip() in CTA_VALUES:
        explicit.add("cta")
    for field, default in _SILENT_TEMPLATE_DEFAULTS.items():
        if field not in form:
            continue
        value = form.get(field) if form.get(field) is not None else ""
        if value != default:
            explicit.add(field)
    saved_ages = clean_age_groups(data.get("age_groups"))
    if saved_ages and saved_ages != ["AGE_18_24", "AGE_25_34"]:
        explicit.add("age_groups")
    if data.get("dayparting_enabled"):
        explicit.add("dayparting")
    if hasattr(form, "getlist") and [item for item in form.getlist("location_ids") if str(item).strip()]:
        explicit.add("location_ids")
    return sorted(explicit)


def drop_unused_optimization_event(data: dict) -> None:
    """JS tắt vẫn gửi COMPLETE_PAYMENT. Mục tiêu không dùng sự kiện thì không lưu."""
    objective = str(data.get("objective") or "")
    info = OBJECTIVE_MATRIX.get(objective) or {}
    goals = info.get("goals") or {}
    goal = str(data.get("optimization_goal") or "")
    if goal not in goals and goals:
        goal = next(iter(goals))
    has_pixel = bool(
        str(data.get("pixel_id") or "").strip()
        or str(data.get("pixel_match") or "").strip()
        or data.get("pixel_map")
    )
    if goal in GOALS_WITHOUT_EVENT:
        data["optimization_event"] = ""
        data["custom_conversion_id"] = ""


def validate_template(template) -> list[str]:
    """Cùng luật với builder.validate. Chỉ câu 'Mục tiêu không hợp lệ' khi key lạ."""
    data = template.as_dict() if hasattr(template, "as_dict") else dict(template)
    if (data.get("objective") or "") not in OBJECTIVE_MATRIX:
        return ["Mục tiêu không hợp lệ."]
    return validate(template_to_spec(template))


def spec_from_form(form) -> dict:
    """Đọc form wizard. Checkbox nhiều giá trị dùng getlist."""
    spec = empty_spec()
    spec["mode"] = form.get("mode") or "manual"
    campaign = spec["campaign"]
    campaign["campaign_name"] = (form.get("campaign_name") or "").strip()
    campaign["objective_type"] = form.get("objective_type") or "TRAFFIC"
    campaign["budget_optimize_on"] = form.get("budget_optimize_on") in ("1", "true", "on", "CBO")
    campaign["budget_mode"] = form.get("budget_mode") or "BUDGET_MODE_DAY"
    campaign["budget_by_currency"] = {cur: _num(form.get(f"budget_{cur}")) for cur in CURRENCIES}
    campaign["budget"] = 0
    campaign["operation_status"] = form.get("operation_status") or "DISABLE"
    campaign["sales_destination"] = form.get("sales_destination") or "WEBSITE"
    campaign["app_promotion_type"] = form.get("app_promotion_type") or "APP_INSTALL"
    campaign["campaign_product_source"] = form.get("campaign_product_source") or "CATALOG"
    campaign["shopping_ads_type"] = form.get("shopping_ads_type") or "PRODUCT"
    adgroup = spec["adgroup"]
    adgroup["adgroup_name"] = (form.get("adgroup_name") or "").strip()
    adgroup["placement_type"] = form.get("placement_type") or "PLACEMENT_TYPE_NORMAL"
    adgroup["placements"] = form.getlist("placements") if hasattr(form, "getlist") else _as_list(form.get("placements"))
    adgroup["promotion_type"] = form.get("promotion_type") or "WEBSITE"
    adgroup["optimization_goal"] = form.get("optimization_goal") or "CLICK"
    adgroup["billing_event"] = form.get("billing_event") or "CPC"
    adgroup["bid_type"] = form.get("bid_type") or "BID_TYPE_NO_BID"
    adgroup["bid_price"] = _num(form.get("bid_price"))
    adgroup["conversion_bid_price"] = _num(form.get("conversion_bid_price"))
    adgroup["budget_mode"] = form.get("adgroup_budget_mode") or "BUDGET_MODE_DAY"
    adgroup["bid_by_currency"] = {cur: _num(form.get(f"bid_{cur}")) for cur in CURRENCIES}
    adgroup["budget"] = 0
    adgroup["schedule_type"] = form.get("schedule_type") or "SCHEDULE_FROM_NOW"
    adgroup["schedule_start_time"] = form.get("schedule_start_time") or ""
    adgroup["schedule_end_time"] = form.get("schedule_end_time") or ""
    adgroup["dayparting"] = form.get("dayparting") or ""
    adgroup["location_ids"] = form.getlist("location_ids") if hasattr(form, "getlist") else _as_list(form.get("location_ids"))
    posted_ages = form.getlist("age_groups") if hasattr(form, "getlist") else form.get("age_groups")
    cleaned_ages = clean_age_groups(posted_ages)
    if cleaned_ages:
        adgroup["age_groups"] = cleaned_ages
    adgroup["gender"] = form.get("gender") or "GENDER_UNLIMITED"
    adgroup["languages"] = form.getlist("languages") if hasattr(form, "getlist") else _as_list(form.get("languages"))
    adgroup["interest_category_ids"] = form.getlist("interest_category_ids") if hasattr(form, "getlist") else _as_list(form.get("interest_category_ids"))
    adgroup["audience_ids"] = [part.strip() for part in (form.get("audience_ids") or "").split(",") if part.strip()]
    adgroup["operating_systems"] = form.getlist("operating_systems") if hasattr(form, "getlist") else _as_list(form.get("operating_systems"))
    adgroup["pixel_id"] = form.get("pixel_id") or ""
    adgroup["pixel_mode"] = form.get("pixel_mode") or "per_account"
    adgroup["pixel_match"] = (form.get("pixel_match") or "").strip()
    adgroup["promotion_target_type"] = form.get("promotion_target_type") or ""
    pixel_by = {}
    keys = form.keys() if hasattr(form, "keys") else []
    for key in keys:
        if str(key).startswith("pixel_for_") and form.get(key):
            pixel_by[str(key)[len("pixel_for_") :]] = form.get(key)
    adgroup["pixel_by_account"] = pixel_by
    adgroup["optimization_event"] = form.get("optimization_event") or ""
    adgroup["custom_conversion_id"] = str(form.get("custom_conversion_id") or "").strip()
    adgroup["pacing"] = form.get("pacing") or "PACING_MODE_SMOOTH"
    adgroup["targeting_optimization_mode"] = form.get("targeting_optimization_mode") or "MANUAL"
    ad = spec["ad"]
    ad["ad_name"] = (form.get("ad_name") or "").strip()
    ad["identity_type"] = form.get("identity_type") or "CUSTOMIZED_USER"
    ad["identity_id"] = form.get("identity_id") or ""
    ad["display_name"] = form.get("display_name") or ""
    ad["auth_code"] = form.get("auth_code") or ""
    ad["ad_format"] = form.get("ad_format") or "SINGLE_VIDEO"
    ad["video_id"] = form.get("video_id") or ""
    ad["image_id"] = form.get("image_id") or ""
    texts = form.getlist("ad_text") if hasattr(form, "getlist") else [form.get("ad_text") or ""]
    ad["ad_texts"] = texts or [""]
    ad["call_to_action"] = form.get("call_to_action") or "LEARN_MORE"
    ad["landing_page_url"] = (form.get("landing_page_url") or "").strip()
    for key in ("utm_source", "utm_medium", "utm_campaign", "utm_content"):
        ad[key] = (form.get(key) or "").strip()
    ad["operation_status"] = form.get("operation_status") or "DISABLE"
    return spec
