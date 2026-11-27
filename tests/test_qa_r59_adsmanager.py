"""Form Ads Manager: trường đã lưu phải được gửi, và route targeting là tùy chọn."""

import json
import sys
from pathlib import Path

import builder

ROOT = Path(__file__).resolve().parents[1]
from tiktok_api import TikTokAPI, TikTokError


class _Form(dict):
    def getlist(self, key):
        value = self.get(key, [])
        if isinstance(value, list):
            return value
        return [value] if value else []


def _template(**extra):
    form = _Form({
        "objective": "TRAFFIC",
        "mode": "legacy",
        "campaign_name": "Camp",
        "adgroup_name": "Nhom",
        "ad_name": "QC",
        "ad_texts": "Xem ngay",
        "landing_url": "https://shop.example/sp",
        "budget_VND": "500000",
        "video_id": "vid-1",
        "identity_mode": "custom",
        "custom_display_name": "AdFlow",
        "placement": "tiktok_pangle",
        "locations": "VN,TH",
        "languages": "vi,en",
        "gender": "GENDER_FEMALE",
        "age_groups": ["AGE_18_24", "AGE_25_34"],
        "cta": "LEARN_MORE",
        "utm": "utm_source=tiktok&utm_medium=cpc&utm_campaign=camp&utm_content=ad",
        "dayparting_enabled": "1",
        "daypart_from": "9",
        "daypart_to": "11",
        "daypart_days": ["0", "1"],
    })
    form.update(extra)
    return builder.form_to_template(form)


def test_template_sends_languages_age_gender_cta_utm_dayparting_and_both_countries():
    template = _template()
    assert template.location_ids == [] or isinstance(template.location_ids, list)
    spec = builder.template_to_spec(template)
    assert spec["adgroup"]["languages"] == ["vi", "en"]
    assert spec["adgroup"]["age_groups"] == ["AGE_18_24", "AGE_25_34"]
    assert spec["adgroup"]["gender"] == "GENDER_FEMALE"
    assert spec["ad"]["call_to_action"] == "LEARN_MORE"
    assert spec["ad"]["utm_source"] == "tiktok"
    assert spec["ad"]["utm_medium"] == "cpc"
    assert spec["adgroup"]["placements"] == ["PLACEMENT_TIKTOK", "PLACEMENT_PANGLE"]
    assert len(spec["adgroup"]["dayparting"]) == 336
    assert set(spec["adgroup"]["dayparting"]) <= {"0", "1"}
    assert spec["adgroup"]["dayparting"][18] == "1"
    mapped = builder.empty_spec()
    mapped["adgroup"]["location_code"] = "VN"
    mapped["adgroup"]["location_codes"] = ["VN", "KH"]
    mapped["adgroup"]["location_ids"] = ["704000000000000001"]
    assert builder.apply_platform_targeting(mapped, "sandbox", builder.fallback_catalog()) is None
    assert "1562822" in mapped["adgroup"]["location_ids"]
    assert "1831722" not in mapped["adgroup"]["location_ids"]
    assert any("Campuchia" in item for item in mapped.get("_warnings") or [])
    body = builder.payloads("7200000000000002001", spec)["adgroup"]
    assert body["placements"] == ["PLACEMENT_TIKTOK", "PLACEMENT_PANGLE"]
    landing = builder.payloads("7200000000000002001", spec)["ad"]["creatives"][0]["landing_page_url"]
    assert "utm_medium=cpc" in landing


def test_blank_interest_is_not_sent_and_lead_catalog_only_for_their_objectives():
    blank = _template(interest_ids=[""])
    spec = builder.template_to_spec(blank)
    assert not spec["adgroup"].get("interest_category_ids")
    lead = _template(objective="LEAD_GENERATION", lead_destination="INSTANT_FORM", lead_form_id="form-9", mode="smart_plus")
    lead_spec = builder.template_to_spec(lead)
    assert lead_spec["ad"]["page_id"] == "form-9"
    traffic = builder.payloads("7200000000000002001", spec)
    assert "page_id" not in (traffic["ad"]["creatives"][0])
    catalog = _template(objective="PRODUCT_SALES", product_source="CATALOG", catalog_id="cat-9", pixel_id="7300000000000003001", optimization_event="COMPLETE_PAYMENT")
    cat_spec = builder.template_to_spec(catalog)
    assert "catalog_id" not in cat_spec["campaign"]
    sent = builder.payloads("7200000000000002001", cat_spec)
    assert "catalog_id" not in sent["campaign"]
    assert sent["adgroup"]["catalog_id"] == "cat-9"
    assert sent["adgroup"]["product_source"] == "CATALOG"
    assert sent["ad"]["creatives"][0]["catalog_id"] == "cat-9"
    assert "catalog_id" not in builder.template_to_spec(_template())["campaign"]
    assert "catalog_id" not in builder.template_to_spec(_template())["adgroup"]


def test_targeting_routes_fall_back_without_calling_live(app, client, monkeypatch):
    page = client.get("/api/targeting/languages?q=viet")
    body = page.get_json()
    assert body["ok"] is True
    assert any(item["id"] == "vi" for item in body["items"])
    regions = client.get("/api/targeting/regions?q=thai").get_json()
    assert regions["ok"] is True
    assert any(item["region_code"] == "TH" and item["id"] == "1605651" for item in regions["items"])
    assert not any(item["region_code"] == "KH" for item in regions["items"])
    monkeypatch.setenv("ADFLOW_MOCK_TOOL_404", "1")
    from appconfig import bind_runtime_config
    store = app.extensions["adflow"]["store"]
    store.set_setting("targeting:mock:7200000000000002001", "")
    warned = client.get("/api/targeting/interests?advertiser_id=7200000000000002001&q=lam").get_json()
    assert warned["fallback"] is True
    assert warned["warning"]
    assert warned["ok"] is True
    bind_runtime_config(app.extensions["adflow"]["config"])


def test_saved_template_matches_4b1ea08_payload():
    volatile = {"request_id", "schedule_start_time"}
    fixture_dir = ROOT / "tests" / "fixtures" / "payload_4b1ea08"

    def scrub(payload):
        return {key: value for key, value in payload.items() if key not in volatile}

    for objective in builder.OBJECTIVE_MATRIX:
        form = {
            "name": "Mau",
            "objective": objective,
            "mode": "legacy" if not builder.OBJECTIVE_MATRIX[objective]["smart_plus"] else "smart_plus",
            "campaign_name": "Camp",
            "adgroup_name": "Nhom",
            "ad_name": "QC",
            "ad_texts": "Noi dung",
            "landing_url": "https://example.com",
            "budget_level": "campaign",
            "budget_type": "lifetime" if objective == "RF_REACH" else "daily",
            "budget_VND": "500000",
            "bid_type": "cost_cap" if objective == "RF_REACH" else "lowest",
            "placement": "tiktok_pangle" if objective == "REACH" else "tiktok",
            "pixel_mode": "single",
            "pixel_id": "7300000000000003001",
            "optimization_event": "COMPLETE_PAYMENT",
            "app_id": "app-demo",
            "product_source": "CATALOG",
            "store_id": "store-demo",
            "shopping_ads_type": "PRODUCT",
            "roas_bid": "2.5",
            "frequency_cap": "3",
            "end_time": "2026-12-01T23:59",
        }
        draft = builder.template_to_spec(builder.form_to_template(form))
        resolved, err = builder.spec_for_account(draft, {"advertiser_id": "7200000000000002001", "currency": "VND"})
        assert not err, objective
        current = builder.payloads("7200000000000002001", resolved)
        previous = json.loads((fixture_dir / f"{objective}.json").read_text(encoding="utf-8"))
        assert scrub(current["campaign"]) == previous["campaign"], objective
        assert scrub(current["adgroup"]) == previous["adgroup"], objective
        assert scrub(current["ad"]) == previous["ad"], objective


def test_explicit_utm_replaces_name_tokens():
    template = _template(utm="utm_campaign={campaign_name}&utm_source=news", campaign_name="Sale A")
    spec = builder.template_to_spec(template)
    sent = builder.payloads("7200000000000002001", spec)
    url = sent["ad"]["creatives"][0]["landing_page_url"]
    assert "utm_campaign=Sale+A" in url
    assert "%7B" not in url
    assert "{campaign_name}" not in url


def test_age_groups_drop_invalid_enums_and_the_saved_value_is_sent():
    form = _Form(
        {
            "objective": "TRAFFIC",
            "mode": "legacy",
            "campaign_name": "Camp",
            "adgroup_name": "Nhom",
            "ad_name": "QC",
            "ad_texts": "Xem ngay",
            "landing_url": "https://shop.example/sp",
            "age_groups": ["AGE_55_100", "NOT_AN_AGE", "AGE_13_17"],
        }
    )
    template = builder.form_to_template(form)
    assert template.age_groups == ["AGE_55_100", "AGE_13_17"]
    sent = builder.payloads("7200000000000002001", builder.template_to_spec(template))
    assert sent["adgroup"]["age_groups"] == ["AGE_55_100", "AGE_13_17"]
    assert "NOT_AN_AGE" not in sent["adgroup"]["age_groups"]


def test_mock_launch_sends_every_verified_country(app):
    from tests.test_qa_r18 import _spec

    store = app.extensions["adflow"]["store"]
    spec = _spec("R59LOC")
    spec["adgroup"]["location_code"] = "VN"
    spec["adgroup"]["location_codes"] = ["VN", "TH", "KH"]
    spec["adgroup"]["location_ids"] = ["704000000000000001"]
    job_id = store.create_job(
        "R59LOC",
        spec,
        [{"advertiser_id": "7200000000000002001", "overrides": {"_item_index": 0}}],
        dry_run=False,
        launch_version="r59-loc",
    )
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    job = store.get_job(job_id)
    item = job["items"][0]
    assert job["status"] == "success", item.get("error")
    ids = [str(value) for value in item["result"]["payloads"]["adgroup"]["location_ids"]]
    assert "1562822" in ids
    assert "1605651" in ids
    assert "1831722" not in ids
    notes = " ".join(str(entry) for entry in (item["result"].get("warnings") or []))
    notes += " " + str(item["result"].get("warning") or "")
    assert "Campuchia" in notes


def test_frozen_app_reads_targeting_static(tmp_path, monkeypatch):
    packed = tmp_path / "data" / "targeting_static.json"
    packed.parent.mkdir()
    packed.write_text('{"countries":[{"id":"ZZ","name":"Frozen"}],"languages":[],"interests":[]}', encoding="utf-8")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    from appconfig import targeting_static_path

    assert targeting_static_path() == packed
    text = (ROOT / "AdFlow.desktop.spec").read_text(encoding="utf-8")
    assert '("data/targeting_static.json", "data")' in text
