"""Wizard GMV Max, app đích web, và Smart+ chỉ OCPM/CPC."""

import builder
from tiktok_api import TikTokAPI, TikTokError

A = "7200000000000002001"


def test_gmv_max_live_sends_roas_and_shop_identity(app):
    template = builder.form_to_template(
        {
            "objective": "GMV_MAX",
            "campaign_name": "Shop live",
            "shopping_ads_type": "LIVE",
            "store_id": "store-demo",
            "roas_bid": "2.5",
            "identity_id": "TT2001",
            "deep_bid_type": "VO_MIN_ROAS",
            "product_specific_type": "ALL",
            "budget_type": "daily",
            "budget_VND": "500000",
        }
    )
    spec = builder.template_to_spec(template)
    assert spec["campaign"]["roas_bid"] == 2.5
    assert spec["campaign"]["identity_id"] == "TT2001"
    body = builder.payloads(A, spec, bc_id="7100000000000001001")
    sent = body["campaign"]
    assert body["path"] == "/campaign/gmv_max/create/"
    assert sent["deep_bid_type"] == "VO_MIN_ROAS"
    assert sent["optimization_goal"] == "VALUE"
    assert "product_specific_type" not in sent
    assert sent["identity_list"] == [{"identity_id": "TT2001", "identity_type": "TT_USER"}]
    store = app.extensions["adflow"]["store"]
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())
    created = api.gmv_max_campaign_create(sent)
    assert created["campaign_id"]
    rejected = dict(sent)
    rejected["roas_bid"] = 0
    rejected["request_id"] = "gmv-no-roas"
    try:
        api.gmv_max_campaign_create(rejected)
    except TikTokError as exc:
        assert "roas_bid" in str(exc)
    else:
        raise AssertionError("GMV thiếu ROAS phải bị từ chối")
    live = dict(sent)
    live.pop("identity_list")
    live["request_id"] = "gmv-no-id"
    try:
        api.gmv_max_campaign_create(live)
    except TikTokError as exc:
        assert "identity" in str(exc)
    else:
        raise AssertionError("GMV LIVE thiếu identity phải bị từ chối")
    missing = builder.template_to_spec(builder.form_to_template({"objective": "GMV_MAX", "shopping_ads_type": "LIVE", "campaign_name": "X", "roas_bid": "1"}))
    assert any("identity" in item for item in builder.validate(missing))


def test_web_app_requires_app_id_and_website_does_not_send_it():
    website = builder.template_to_spec(
        builder.form_to_template(
            {
                "objective": "WEB_CONVERSIONS",
                "sales_destination": "WEBSITE",
                "app_id": "should-not-send",
                "campaign_name": "Web",
                "optimization_goal": "CONVERT",
                "billing_event": "OCPM",
            }
        )
    )
    assert website["campaign"]["app_id"] == ""
    assert website["adgroup"].get("app_id", "") == ""
    app_dest = builder.template_to_spec(
        builder.form_to_template(
            {
                "objective": "WEB_CONVERSIONS",
                "sales_destination": "APP",
                "app_id": "app-demo-android",
                "campaign_name": "App",
                "optimization_goal": "CONVERT",
                "billing_event": "OCPM",
            }
        )
    )
    assert app_dest["campaign"]["app_id"] == "app-demo-android"
    missing = builder.template_to_spec(
        builder.form_to_template(
            {
                "objective": "WEB_CONVERSIONS",
                "sales_destination": "WEB_AND_APP",
                "campaign_name": "Both",
                "optimization_goal": "CONVERT",
                "billing_event": "OCPM",
            }
        )
    )
    assert any("Đích Web và App chưa được bật." in item for item in builder.validate(missing))


def test_smart_plus_rejects_billing_other_than_ocpm_or_cpc_and_pangle_is_both_placements():
    spec = builder.template_to_spec(
        builder.form_to_template(
            {
                "mode": "smart_plus",
                "objective": "WEB_CONVERSIONS",
                "campaign_name": "Smart",
                "optimization_goal": "CONVERT",
                "billing_event": "OCPM",
            }
        )
    )
    spec["adgroup"]["billing_event"] = "CPM"
    assert any("OCPM hoặc CPC" in item for item in builder.validate(spec))
    place_type, places = builder.placements_from_ui("tiktok_pangle")
    assert place_type == "PLACEMENT_TYPE_NORMAL"
    assert places == ["PLACEMENT_TIKTOK", "PLACEMENT_PANGLE"]


def test_wizard_lists_shop_identities_and_gmv_fields(client, app):
    page = client.get("/wizard").get_data(as_text=True)
    assert 'name="roas_bid"' in page
    assert 'name="deep_bid_type" value="VO_MIN_ROAS"' in page
    assert 'name="product_specific_type" value="ALL"' in page
    assert "ước tính tự động" in page or "inventory/estimate" in page
    assert "Shop " in page
    store = app.extensions["adflow"]["store"]
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())
    rows = api.identity_get(A).get("identity_list") or []
    assert any(row.get("identity_type") == "TT_USER" for row in rows)
