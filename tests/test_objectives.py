import builder
from builder import OBJECTIVE_MATRIX, combo_errors, validate


def _base():
    spec = builder.empty_spec()
    spec["campaign"]["campaign_name"] = "Muc tieu"
    spec["adgroup"]["adgroup_name"] = "Nhom"
    spec["ad"]["ad_name"] = "Quang cao"
    spec["ad"]["display_name"] = "AdFlow"
    spec["ad"]["video_id"] = "demo-video"
    spec["ad"]["ad_texts"] = ["Noi dung"]
    spec["ad"]["landing_page_url"] = "https://example.com"
    spec["campaign"]["budget"] = 300000
    spec["adgroup"]["budget"] = 300000
    return spec


def test_every_objective_has_a_valid_manual_combo():
    assert set(OBJECTIVE_MATRIX) == {
        "REACH",
        "RF_REACH",
        "TRAFFIC",
        "VIDEO_VIEWS",
        "ENGAGEMENT",
        "APP_PROMOTION",
        "LEAD_GENERATION",
        "WEB_CONVERSIONS",
        "PRODUCT_SALES",
        "GMV_MAX",
    }
    for objective, info in OBJECTIVE_MATRIX.items():
        spec = _base()
        spec["campaign"]["objective_type"] = objective
        spec["campaign"]["budget_mode"] = info["budget_modes"][0]
        if objective == "GMV_MAX":
            spec["campaign"]["shopping_ads_type"] = "PRODUCT"
            spec["campaign"]["store_id"] = "store-demo"
            spec["campaign"]["roas_bid"] = 2.5
            assert validate(spec) == []
            body = builder.payloads("1", spec, bc_id="bc-demo")
            assert body["mode"] == "gmv_max"
            assert body["campaign"]["shopping_ads_type"] == "PRODUCT"
            assert body["campaign"]["roas_bid"] == 2.5
            assert body["campaign"]["deep_bid_type"] == "VO_MIN_ROAS"
            assert body["campaign"]["product_specific_type"] == "ALL"
            assert body["path"] == "/campaign/gmv_max/create/"
            continue
        if objective == "APP_PROMOTION":
            spec["campaign"]["app_id"] = "app-demo"
        goal = next(iter(info["goals"]))
        rule = info["goals"][goal]
        spec["adgroup"]["optimization_goal"] = goal
        spec["adgroup"]["billing_event"] = rule["billing_events"][0]
        spec["adgroup"]["bid_type"] = rule["bid_types"][0]
        if spec["adgroup"]["bid_type"] == "BID_TYPE_CUSTOM":
            spec["adgroup"]["bid_price"] = 10000
            spec["adgroup"]["conversion_bid_price"] = 10000
        spec["adgroup"]["schedule_type"] = info["schedule_types"][0]
        if info["promotion_types"]:
            spec["adgroup"]["promotion_type"] = info["promotion_types"][0]
        spec["adgroup"]["placements"] = info["placements"][:1]
        if objective == "RF_REACH":
            spec["adgroup"]["schedule_end_time"] = "2026-12-01 00:00:00"
            spec["adgroup"]["frequency"] = 3
            spec["adgroup"]["frequency_schedule"] = 7
            spec["campaign"]["store_id"] = ""
        if info.get("pixel") == "required":
            spec["adgroup"]["pixel_id"] = "7300000000000003002"
            spec["adgroup"]["optimization_event"] = "COMPLETE_PAYMENT"
        assert combo_errors(spec) == [], objective
        assert validate(spec) == [], objective


def test_rejects_illegal_pair():
    spec = _base()
    spec["campaign"]["objective_type"] = "REACH"
    spec["adgroup"]["optimization_goal"] = "CLICK"
    spec["adgroup"]["billing_event"] = "CPC"
    assert any("tối ưu" in item for item in combo_errors(spec))


def test_validate_template_accepts_ten_objectives():
    for objective in builder.OBJECTIVE_MATRIX:
        template = builder.form_to_template({"objective": objective, "pixel_mode": "single", "pixel_match": "shop", "product_source": "CATALOG", "app_id": "app-1", "frequency_cap": "3"})
        errors = builder.validate_template(template)
        assert "Mục tiêu không hợp lệ." not in errors
        assert template.pixel_mode in ("single", "per_account")
        assert template.app_id == "app-1"
    mapped = builder.form_to_template({"pixel_map[7201]": "px-1", "pixel_mode": "per_account", "objective": "WEB_CONVERSIONS"})
    assert mapped.pixel_map["7201"] == "px-1"
    assert builder.validate_template(builder.TemplateData({"objective": "NOPE"})) == ["Mục tiêu không hợp lệ."]
    assert builder.OBJECTIVE_MATRIX["PRODUCT_SALES"]["smart_plus"] is False
    assert builder.OBJECTIVE_MATRIX["GMV_MAX"]["endpoint"] == "gmv_max"
    assert builder.pixel_requirement("PRODUCT_SALES", "", "CATALOG") == "required"
    assert builder.pixel_requirement("PRODUCT_SALES", "", "TIKTOK_SHOP") == "hidden"
    assert builder.pixel_requirement("PRODUCT_SALES", "", "STORE") == "hidden"


def test_smart_plus_blocked_for_traffic():
    spec = _base()
    spec["mode"] = "smart_plus"
    spec["campaign"]["objective_type"] = "TRAFFIC"
    assert any("Smart+" in item for item in validate(spec))
