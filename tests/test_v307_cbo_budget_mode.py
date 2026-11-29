"""29/11 15:42: khách tạo chiến dịch bị TikTok từ chối «Budget mode is invalid.».
TikTok: bật CBO thì ngân sách ngày phải gửi BUDGET_MODE_DYNAMIC_DAILY_BUDGET (trừ REACH/VIDEO_VIEWS/ENGAGEMENT)."""
import builder


def test_cbo_daily_becomes_dynamic_for_listed_objectives():
    for objective in ("TRAFFIC", "APP_PROMOTION", "WEB_CONVERSIONS", "LEAD_GENERATION", "PRODUCT_SALES"):
        assert builder.cbo_campaign_budget_mode("BUDGET_MODE_DAY", True, objective) == "BUDGET_MODE_DYNAMIC_DAILY_BUDGET"


def test_other_cases_unchanged():
    assert builder.cbo_campaign_budget_mode("BUDGET_MODE_DAY", True, "REACH") == "BUDGET_MODE_DAY"
    assert builder.cbo_campaign_budget_mode("BUDGET_MODE_DAY", True, "ENGAGEMENT") == "BUDGET_MODE_DAY"
    assert builder.cbo_campaign_budget_mode("BUDGET_MODE_TOTAL", True, "TRAFFIC") == "BUDGET_MODE_TOTAL"
    assert builder.cbo_campaign_budget_mode("BUDGET_MODE_DAY", False, "TRAFFIC") == "BUDGET_MODE_DAY"
    assert builder.cbo_campaign_budget_mode("BUDGET_MODE_INFINITE", False, "TRAFFIC") == "BUDGET_MODE_INFINITE"


def test_default_template_body_is_accepted_shape():
    spec = builder.empty_spec()  # mặc định: TRAFFIC, CBO, ngân sách ngày
    spec["campaign"]["budget"] = 50
    bodies = builder.payloads("7200000000000002001", spec)
    assert bodies["campaign"]["budget_mode"] == "BUDGET_MODE_DYNAMIC_DAILY_BUDGET"
    assert bodies["campaign"]["budget"] == 50.0
