"""Các mục N-62 từ review M1. Mỗi việc có một test trước khi sửa hành vi."""

import builder
from app import _execute
from guard import check_spec, load_guard
from tests.test_qa_r18 import _csrf, _spec
from tiktok_api import TikTokAPI, TikTokError


def test_under_settings_min_warns_and_under_api_floor_blocks():
    config = load_guard(None)
    campaign = _spec("N62")
    campaign["campaign"]["budget_optimize_on"] = True
    campaign["campaign"]["budget"] = 300_000
    warned = check_spec(config, campaign, {"currency": "VND"})
    assert warned.status == "warn"
    assert "500.000 VND" in warned.reasons[0]
    assert "cấu hình" in warned.reasons[0]
    campaign["campaign"]["budget"] = 150_000
    blocked = check_spec(config, campaign, {"currency": "VND"})
    assert blocked.status == "block"
    group = _spec("N62G")
    group["campaign"]["budget_optimize_on"] = False
    group["adgroup"]["budget"] = 150_000
    group["adgroup"]["budget_mode"] = "BUDGET_MODE_DAY"
    assert check_spec(config, group, {"currency": "VND"}).status == "block"
    group["adgroup"]["budget"] = 250_000
    assert check_spec(config, group, {"currency": "VND"}).status == "ok"
    low_campaign = _spec("N62USD")
    low_campaign["campaign"]["budget"] = 30
    assert check_spec(config, low_campaign, {"currency": "USD"}).status == "block"


def test_mock_rejects_the_wrong_budget_array(app):
    store = app.extensions["adflow"]["store"]
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token(), mode="mock")
    camp = api.campaign_create({"advertiser_id": "7200000000000002001", "campaign_name": "N62", "objective_type": "TRAFFIC"})
    daily = api.adgroup_create(
        {
            "advertiser_id": "7200000000000002001",
            "campaign_id": camp["campaign_id"],
            "adgroup_name": "Ngay",
            "budget": 1_000_000,
            "budget_mode": "BUDGET_MODE_DAY",
        }
    )["adgroup_id"]
    lifetime = api.adgroup_create(
        {
            "advertiser_id": "7200000000000002001",
            "campaign_id": camp["campaign_id"],
            "adgroup_name": "Doi",
            "budget": 1_000_000,
            "budget_mode": "BUDGET_MODE_TOTAL",
        }
    )["adgroup_id"]
    try:
        api.adgroup_budgets_update("7200000000000002001", "BUDGET_MODE_TOTAL", [{"adgroup_id": daily, "budget": 1_100_000}])
        raised = False
    except TikTokError as exc:
        raised = exc.code == 40002
    assert raised
    try:
        api.adgroup_budgets_update("7200000000000002001", "BUDGET_MODE_DAY", [{"adgroup_id": lifetime, "budget": 1_100_000}])
        raised = False
    except TikTokError as exc:
        raised = exc.code == 40002
    assert raised


def test_execute_without_a_store_still_guards(app):
    class Api:
        def __init__(self):
            self.budget = None

        def adgroup_get(self, advertiser_id):
            return {"list": [{"adgroup_id": "AG1", "budget": 40_000_000, "budget_mode": "BUDGET_MODE_TOTAL"}]}

        def adgroup_budget_update(self, advertiser_id, adgroup_id, budget):
            self.budget = budget

    api = Api()
    note = _execute(api, "7200000000000002001", {"action": "increase_budget"}, 50)
    assert api.budget is None
    assert "Chưa đọc được tiền tệ" in note


def test_eur_has_a_default_minimum():
    config = load_guard(None)
    assert check_budget_ok(config, "campaign", 100)
    assert check_budget_ok(config, "adgroup", 30)
    blocked = __import__("guard").check_budget(config, "adgroup", "EUR", 10)
    assert blocked.status == "block"
    assert "chưa cấu hình" not in blocked.reasons[0].lower()


def check_budget_ok(config, level, amount):
    from guard import check_budget

    verdict = check_budget(config, level, "EUR", amount)
    assert verdict.status == "ok", verdict.reasons
    return True


def test_plan_post_without_csrf_is_rejected(client, app):
    store = app.extensions["adflow"]["store"]
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token(), mode="mock")
    campaign_id = api.campaign_create(
        {
            "advertiser_id": "7200000000000002001",
            "campaign_name": "N62CSRF",
            "objective_type": "TRAFFIC",
            "operation_status": "ENABLE",
            "budget": 1_000_000,
            "budget_mode": "BUDGET_MODE_TOTAL",
            "budget_optimize_on": True,
        }
    )["campaign_id"]
    token = _csrf(client, "/campaigns?refresh=1")
    preview = client.post(
        "/campaigns/bulk/preview",
        data={"csrf": token, "level": "campaign", "action": "disable", "items": [f"7200000000000002001:{campaign_id}"]},
    )
    page = preview.get_data(as_text=True)
    assert 'name="csrf"' in page
    plan_id = store._all("SELECT plan_id, digest FROM write_plans ORDER BY rowid DESC LIMIT 1")[0]
    rejected = client.post("/campaigns/bulk/execute", data={"plan_id": plan_id["plan_id"], "digest": plan_id["digest"]})
    assert rejected.status_code == 400
    assert store.get_plan(plan_id["plan_id"])["used_at"] in (None, "")


def test_json_query_brace_is_kept_and_multilayer_encoding_is_not():
    raw = "https://shop.example/item?meta=%7B%22k%22%3A1%7D"
    spec = builder.template_to_spec(builder.form_to_template({"objective": "TRAFFIC", "landing_url": raw, "campaign_name": "N62", "video_id": "v"}))
    assert builder.landing_url_error(raw) is None
    assert not any("ngoặc" in item for item in builder.validate(spec))
    sent = builder.payloads("7200000000000002001", spec)["ad"]["creatives"][0]["landing_page_url"]
    assert "%7B" in sent or "%7b" in sent.lower()
    assert builder.landing_url_error("https://shop.example/item?meta=%257B%2522k%2522%257D")
    assert builder.landing_url_error("https://shop.example/%25257Bkhong_ro%25257D")
