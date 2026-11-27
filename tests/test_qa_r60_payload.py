"""N-60: CTA hiển thị đúng byte sẽ gửi, danh mục đủ trường v1.3, URL không còn ngoặc."""

import builder
from bulk import ItemRunner
from tests.test_qa_r59_adsmanager import _Form


def _base(**extra):
    form = _Form(
        {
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
        }
    )
    form.update(extra)
    return form


def test_old_template_shows_and_sends_learn_more():
    saved = {"objective": "TRAFFIC", "cta": "SHOP_NOW", "campaign_name": "Camp", "landing_url": "https://shop.example/sp"}
    assert builder.shown_cta(saved, is_new=False) == "LEARN_MORE"
    sent = builder.payloads("7200000000000002001", builder.template_to_spec(saved))
    assert sent["ad"]["creatives"][0]["call_to_action"] == "LEARN_MORE"


def test_new_template_persists_shop_now():
    template = builder.form_to_template(_base(cta="SHOP_NOW"))
    assert "cta" in template.explicit_fields
    assert template.cta == "SHOP_NOW"
    assert builder.shown_cta(template, is_new=False) == "SHOP_NOW"
    sent = builder.payloads("7200000000000002001", builder.template_to_spec(template))
    assert sent["ad"]["creatives"][0]["call_to_action"] == "SHOP_NOW"


def test_picked_cta_is_sent():
    template = builder.form_to_template(_base(cta="SIGN_UP"))
    assert builder.shown_cta(template, is_new=False) == "SIGN_UP"
    sent = builder.payloads("7200000000000002001", builder.template_to_spec(template))
    assert sent["ad"]["creatives"][0]["call_to_action"] == "SIGN_UP"


def test_new_form_selects_shop_now_and_old_form_selects_learn_more(client, app):
    fresh = client.get("/campaigns/new").get_data(as_text=True)
    assert 'value="SHOP_NOW" title="SHOP_NOW" selected' in fresh
    store = app.extensions["adflow"]["store"]
    tid = store.save_template(
        "Mau cu",
        {"objective": "TRAFFIC", "cta": "SHOP_NOW", "campaign_name": "Camp", "explicit_fields": []},
    )
    old = client.get(f"/templates/{tid}").get_data(as_text=True)
    assert 'value="LEARN_MORE" title="LEARN_MORE" selected' in old
    assert 'value="SHOP_NOW" title="SHOP_NOW" selected' not in old


def test_catalog_payload_has_bc_and_video_shopping_type():
    template = builder.form_to_template(
        _base(
            objective="PRODUCT_SALES",
            product_source="CATALOG",
            catalog_id="cat-9",
            catalog_authorized_bc_id="7100000000000001001",
            pixel_id="7300000000000003001",
            optimization_event="COMPLETE_PAYMENT",
        )
    )
    sent = builder.payloads("7200000000000002001", builder.template_to_spec(template))
    assert "catalog_id" not in sent["campaign"]
    assert sent["adgroup"]["catalog_id"] == "cat-9"
    assert sent["adgroup"]["catalog_authorized_bc_id"] == "7100000000000001001"
    assert sent["adgroup"]["shopping_ads_type"] == "VIDEO"
    assert sent["adgroup"]["shopping_ads_retargeting_type"] == "OFF"
    assert sent["adgroup"]["product_source"] == "CATALOG"
    chosen = builder.form_to_template(
        _base(
            objective="PRODUCT_SALES",
            product_source="CATALOG",
            catalog_id="cat-9",
            catalog_authorized_bc_id="7100000000000001001",
            shopping_ads_retargeting_type="LAB1",
            pixel_id="7300000000000003001",
        )
    )
    chosen_sent = builder.payloads("7200000000000002001", builder.template_to_spec(chosen))
    assert chosen_sent["adgroup"]["shopping_ads_retargeting_type"] == "LAB1"


def test_catalog_live_guard_names_the_missing_field_and_mock_does_not(monkeypatch):
    template = builder.form_to_template(
        _base(objective="PRODUCT_SALES", product_source="CATALOG", catalog_id="cat-9", pixel_id="7300000000000003001")
    )
    spec = builder.template_to_spec(template)
    spec["adgroup"].pop("shopping_ads_type", None)
    missing_both = builder.catalog_live_block(spec, "")
    assert missing_both
    assert "shopping_ads_type" in missing_both
    assert "catalog_authorized_bc_id" in missing_both
    spec["adgroup"]["shopping_ads_type"] = "VIDEO"
    spec["adgroup"]["catalog_authorized_bc_id"] = "7100000000000001001"
    assert builder.catalog_live_block(spec, "") is None
    spec["adgroup"].pop("shopping_ads_retargeting_type", None)
    missing_retarget = builder.catalog_live_block(spec, "")
    assert missing_retarget
    assert "shopping_ads_retargeting_type" in missing_retarget

    monkeypatch.setattr(builder, "validate", lambda merged: [])
    item = {"advertiser_id": "7200000000000002001", "bc_id": "", "overrides": {"_item_index": 0}}
    bare = builder.template_to_spec(template)
    bare["adgroup"].pop("shopping_ads_type", None)
    bare["adgroup"].pop("catalog_authorized_bc_id", None)

    from appconfig import bind_runtime_config

    class _Mode:
        mode = "live"

    for selected in ("live", "sandbox"):
        spec = builder.template_to_spec(template)
        spec["adgroup"].pop("shopping_ads_type", None)
        spec["adgroup"].pop("catalog_authorized_bc_id", None)
        _Mode.mode = selected
        bind_runtime_config(_Mode())
        try:
            blocked = ItemRunner(lambda: None, store=None).call(item, spec, dry_run=True)
        finally:
            bind_runtime_config(None)
        assert blocked["ok"] is False
        assert "Sandbox hoặc Live" in blocked["errors"][0]
        assert "catalog_authorized_bc_id" in blocked["errors"][0]

    mock = ItemRunner(lambda: None, store=None).call(dict(item), builder.template_to_spec(template), dry_run=True)
    assert mock["ok"] is True
    assert "Sandbox hoặc Live" not in " ".join(mock.get("errors") or [])


def test_landing_url_encodes_known_tokens_and_rejects_unknown_braces():
    spec = builder.template_to_spec(
        _base(
            landing_url="https://shop.example/{ad_name}?ref={campaign_name}",
            campaign_name="Sale A",
            ad_name="QC 1",
        )
    )
    url = builder.payloads("7200000000000002001", spec)["ad"]["creatives"][0]["landing_page_url"]
    path, query = url.split("?", 1)
    assert path == "https://shop.example/QC%201"
    assert "ref=Sale+A" in query or "ref=Sale%20A" in query
    assert "{" not in url and "}" not in url
    bad = builder.template_to_spec(_base(landing_url="https://shop.example/{khong_ro}"))
    errors = builder.validate(bad)
    assert any("không gửi dấu ngoặc" in item.lower() or "Không gửi dấu ngoặc" in item for item in errors)
    cleaned = builder.payloads("7200000000000002001", bad)["ad"]["creatives"][0]["landing_page_url"]
    assert "{" not in cleaned and "}" not in cleaned
    assert "%7b" not in cleaned.lower()
    encoded = builder.template_to_spec(
        _base(
            landing_url="https://shop.example/%7Bcampaign_name%7D?ref=%7bad_name%7d",
            campaign_name="Sale A",
            ad_name="QC 1",
        )
    )
    encoded_url = builder.payloads("7200000000000002001", encoded)["ad"]["creatives"][0]["landing_page_url"]
    encoded_path, encoded_query = encoded_url.split("?", 1)
    assert encoded_path == "https://shop.example/Sale%20A"
    assert "ref=QC+1" in encoded_query or "ref=QC%201" in encoded_query
    assert "%7b" not in encoded_url.lower()
    encoded_bad = builder.template_to_spec(_base(landing_url="https://shop.example/%7Bkhong_ro%7D"))
    assert any("Không gửi dấu ngoặc" in item for item in builder.validate(encoded_bad))
    encoded_cleaned = builder.payloads("7200000000000002001", encoded_bad)["ad"]["creatives"][0]["landing_page_url"]
    assert "%7b" not in encoded_cleaned.lower() and "{" not in encoded_cleaned


def test_all_skipped_countries_create_nothing(app):
    from tests.test_qa_r18 import _spec
    from tiktok_api import TikTokAPI

    advertiser = "7200000000000002001"
    store = app.extensions["adflow"]["store"]
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())
    spec = _spec("R60SKIP")
    spec["adgroup"]["location_code"] = "KH"
    spec["adgroup"]["location_codes"] = ["KH", "LA"]
    spec["adgroup"]["location_ids"] = ["704000000000000001"]
    before = [row.get("campaign_name") for row in (api.campaign_get(advertiser).get("list") or [])]
    job_id = store.create_job(
        "R60SKIP",
        spec,
        [{"advertiser_id": advertiser, "overrides": {"_item_index": 0}}],
        dry_run=False,
        launch_version="r60-skip",
    )
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    job = store.get_job(job_id)
    item = job["items"][0]
    assert job["status"] == "failed"
    assert "không còn vị trí" in (item.get("error") or "")
    after = [row.get("campaign_name") for row in (api.campaign_get(advertiser).get("list") or [])]
    assert after == before
    assert not any(row.get("adgroup_id") for row in (api.adgroup_get(advertiser).get("list") or []) if "R60SKIP" in str(row.get("adgroup_name") or ""))


def test_partial_country_list_still_sends_the_verified_id(app):
    from tests.test_qa_r18 import _spec

    advertiser = "7200000000000002001"
    store = app.extensions["adflow"]["store"]
    spec = _spec("R60PART")
    spec["adgroup"]["location_code"] = "VN"
    spec["adgroup"]["location_codes"] = ["VN", "KH"]
    spec["adgroup"]["location_ids"] = ["704000000000000001"]
    job_id = store.create_job(
        "R60PART",
        spec,
        [{"advertiser_id": advertiser, "overrides": {"_item_index": 0}}],
        dry_run=False,
        launch_version="r60-part",
    )
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    job = store.get_job(job_id)
    item = job["items"][0]
    assert job["status"] == "success", item.get("error")
    ids = [str(value) for value in item["result"]["payloads"]["adgroup"]["location_ids"]]
    assert ids == ["1562822"]
    notes = " ".join(str(entry) for entry in (item["result"].get("warnings") or []))
    notes += " " + str(item["result"].get("warning") or "")
    assert "Campuchia" in notes
