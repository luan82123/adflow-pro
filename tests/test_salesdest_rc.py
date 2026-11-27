"""Sales destination trên campaign/create. Chỉ mock. Không gọi TikTok thật."""

import time

from tiktok_api import TikTokAPI, TikTokError

import builder

A = "7200000000000002001"
USD = "7200000000000002010"
VND = "7200000000000002006"
USD_B = "7200000000000002002"
USD_C = "7200000000000002011"


def _website_spec():
    return builder.template_to_spec(
        builder.form_to_template(
            {
                "mode": "manual",
                "objective": "WEB_CONVERSIONS",
                "sales_destination": "WEBSITE",
                "campaign_name": "Web",
                "adgroup_name": "Nhom",
                "ad_name": "QC",
                "ad_texts": "Noi dung",
                "landing_url": "https://example.com",
                "budget_VND": "500000",
                "budget_USD": "50",
                "video_id": "v",
                "identity_mode": "custom",
                "custom_display_name": "AdFlow",
                "optimization_goal": "CONVERT",
                "billing_event": "OCPM",
                "optimization_event": "COMPLETE_PAYMENT",
                "pixel_id": "7300000000000003001",
                "pixel_mode": "single",
            }
        )
    )


def test_website_conversions_use_the_sales_objective_form():
    body = builder.payloads(A, _website_spec())["campaign"]
    assert body["objective_type"] == "WEB_CONVERSIONS"
    assert body["virtual_objective_type"] == "SALES"
    assert body["sales_destination"] == "WEBSITE"


def test_mock_rejects_sales_destination_without_the_sales_objective(app):
    store = app.extensions["adflow"]["store"]
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())
    try:
        api.campaign_create(
            {
                "advertiser_id": A,
                "campaign_name": "Thieu virtual",
                "objective_type": "WEB_CONVERSIONS",
                "sales_destination": "WEBSITE",
            }
        )
    except TikTokError as exc:
        assert exc.code == 40002
        assert "Sales destination not supported" in str(exc)
    else:
        raise AssertionError("sales_destination không có virtual_objective_type phải bị 40002")
    try:
        api.campaign_create(
            {
                "advertiser_id": A,
                "campaign_name": "Sai virtual",
                "objective_type": "TRAFFIC",
                "virtual_objective_type": "SALES",
                "sales_destination": "WEBSITE",
            }
        )
    except TikTokError as exc:
        assert exc.code == 40002
    else:
        raise AssertionError("SALES trên TRAFFIC phải bị 40002")


def test_app_destination_is_blocked_for_website_conversions():
    spec = builder.template_to_spec(
        builder.form_to_template(
            {
                "objective": "WEB_CONVERSIONS",
                "sales_destination": "APP",
                "app_id": "app-demo-android",
                "campaign_name": "App",
                "video_id": "v",
                "budget_VND": "500000",
            }
        )
    )
    errors = builder.validate(spec)
    assert any("Đích App cần mục tiêu Bán sản phẩm + Catalog." in item for item in errors)


def test_web_and_app_is_blocked_without_an_allowlist():
    spec = builder.template_to_spec(
        builder.form_to_template(
            {
                "objective": "WEB_CONVERSIONS",
                "sales_destination": "WEB_AND_APP",
                "app_id": "app-demo-android",
                "campaign_name": "Both",
                "video_id": "v",
                "budget_VND": "500000",
            }
        )
    )
    errors = builder.validate(spec)
    assert errors
    assert any("Web" in item and "App" in item for item in errors)


def test_other_objectives_omit_sales_fields():
    for objective in ("REACH", "TRAFFIC", "VIDEO_VIEWS", "LEAD_GENERATION", "APP_PROMOTION", "PRODUCT_SALES"):
        form = {
            "objective": objective,
            "campaign_name": "Camp",
            "adgroup_name": "Nhom",
            "ad_name": "QC",
            "ad_texts": "Noi dung",
            "landing_url": "https://example.com",
            "budget_VND": "500000",
            "video_id": "v",
            "identity_mode": "custom",
            "custom_display_name": "AdFlow",
            "app_id": "app-demo",
            "pixel_id": "7300000000000003001",
            "pixel_mode": "single",
            "product_source": "CATALOG",
            "store_id": "store-demo",
            "frequency_cap": "3",
            "end_time": "2026-12-01T23:59",
        }
        body = builder.payloads(A, builder.template_to_spec(builder.form_to_template(form)))["campaign"]
        assert "sales_destination" not in body, objective
        assert "virtual_objective_type" not in body, objective


def test_mau_1_reaches_ad_create_on_three_usd_and_one_vnd(client, app):
    from tests.test_taothat_rc import _form, _open_mapping, _save_template

    store = app.extensions["adflow"]["store"]
    rows = store.list_accounts()
    for row in rows:
        if row["advertiser_id"] in (A, USD_B, USD_C):
            row["currency"] = "USD"
        if row["advertiser_id"] == VND:
            row["currency"] = "VND"
    store.replace_accounts(rows)
    tid = _save_template(store, mode="manual", video_id="v", identity_mode="tiktok")
    accounts = [A, USD_B, USD, VND]
    pixels = {
        A: "7300000000000003001",
        USD_B: "7300000000000003001",
        USD: "7300000000000003010",
        VND: "7300000000000003003",
    }
    # 2002 has no pixel of its own. Share Hanoi's pixel so the row is not dropped for a missing pixel.
    owned = store.list_pixels()
    for row in owned:
        if str(row.get("pixel_id")) == "7300000000000003001":
            links = list(row.get("linked_advertiser_ids") or [])
            if USD_B not in [str(item) for item in links]:
                links.append(USD_B)
            row["linked_advertiser_ids"] = links
    store.replace_pixels(owned)
    token, _html = _open_mapping(client, store, tid, accounts)
    campaigns = []
    ads = []
    original_campaign = TikTokAPI.campaign_create
    original_ad = TikTokAPI.ad_create

    def campaign(self, body):
        campaigns.append(body)
        return original_campaign(self, body)

    def ad(self, body):
        ads.append(body)
        return original_ad(self, body)

    TikTokAPI.campaign_create = campaign
    TikTokAPI.ad_create = ad
    try:
        data = {
            "csrf": token,
            "action": "run",
            "adv": accounts,
            "job_name": "Mau 1",
            "guard_confirm": "1",
        }
        for adv in accounts:
            data[f"include_{adv}"] = "1"
            data[f"pixel_{adv}"] = pixels[adv]
        response = client.post("/bulk", data=data, follow_redirects=False)
        assert "/jobs/" in (response.headers.get("Location") or ""), response.headers.get("Location")
        job_id = int(response.headers["Location"].rstrip("/").split("/")[-1])
        deadline = time.time() + 8
        job = store.get_job(job_id)
        while time.time() < deadline and job["status"] not in ("success", "failed", "partial"):
            time.sleep(0.05)
            job = store.get_job(job_id)
    finally:
        TikTokAPI.campaign_create = original_campaign
        TikTokAPI.ad_create = original_ad
    assert job["status"] == "success", [(item["advertiser_id"], item.get("error")) for item in job["items"]]
    assert len(ads) == 4
    usd_body = next(body for body in campaigns if str(body.get("advertiser_id")) == USD)
    assert usd_body["objective_type"] == "WEB_CONVERSIONS"
    assert usd_body["virtual_objective_type"] == "SALES"
    assert usd_body["sales_destination"] == "WEBSITE"


def _smart_spec():
    spec = _website_spec()
    spec["mode"] = "smart_plus"
    return spec


def test_smart_plus_website_conversions_omit_virtual_objective_and_run(client, app):
    body = builder.payloads(A, _smart_spec())["campaign"]
    assert body["objective_type"] == "WEB_CONVERSIONS"
    assert body["sales_destination"] == "WEBSITE"
    assert "virtual_objective_type" not in body
    assert builder.sales_campaign_error(body, "smart_plus_campaign_create") == ""
    store = app.extensions["adflow"]["store"]
    from tests.test_taothat_rc import _form, _open_mapping, _save_template

    tid = _save_template(store, mode="smart_plus", video_id="v", identity_mode="custom", custom_display_name="AdFlow")
    token, _html = _open_mapping(client, store, tid, [A])
    ads = []
    groups = []
    original_ad = TikTokAPI.ad_create
    original_group = TikTokAPI.smart_plus_adgroup_create

    def ad(self, payload):
        ads.append(payload)
        return original_ad(self, payload)

    def group(self, payload):
        groups.append(payload)
        return original_group(self, payload)

    TikTokAPI.ad_create = ad
    TikTokAPI.smart_plus_adgroup_create = group
    # Smart+ ad create uses smart_plus_ad_create, not ad_create.
    original_smart_ad = TikTokAPI.smart_plus_ad_create

    def smart_ad(self, payload):
        ads.append(payload)
        return original_smart_ad(self, payload)

    TikTokAPI.smart_plus_ad_create = smart_ad
    try:
        response = client.post(
            "/bulk",
            data={
                "csrf": token,
                "action": "run",
                "adv": A,
                f"include_{A}": "1",
                f"pixel_{A}": "7300000000000003001",
                "job_name": "Smart Sales",
                "guard_confirm": "1",
            },
            follow_redirects=False,
        )
        assert "/jobs/" in (response.headers.get("Location") or "")
        job_id = int(response.headers["Location"].rstrip("/").split("/")[-1])
        deadline = time.time() + 8
        job = store.get_job(job_id)
        while time.time() < deadline and job["status"] not in ("success", "failed", "partial"):
            time.sleep(0.05)
            job = store.get_job(job_id)
    finally:
        TikTokAPI.ad_create = original_ad
        TikTokAPI.smart_plus_adgroup_create = original_group
        TikTokAPI.smart_plus_ad_create = original_smart_ad
    assert job["status"] == "success", (job.get("items") or [{}])[0].get("error")
    assert groups and ads


def test_mock_smart_plus_rejects_virtual_objective_and_logs(app):
    store = app.extensions["adflow"]["store"]
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())
    before = len(api.adgroup_get(A).get("list") or [])
    from money_gateway import Intent, call

    body = {
        "advertiser_id": A,
        "campaign_name": "Smart virtual",
        "objective_type": "WEB_CONVERSIONS",
        "sales_destination": "WEBSITE",
        "virtual_objective_type": "SALES",
        "budget_mode": "BUDGET_MODE_DAY",
        "budget": 500000,
        "operation_status": "DISABLE",
    }
    try:
        call(
            api,
            "smart_plus_campaign_create",
            body,
            intent=Intent(store=store, advertiser_id=A, kind="probe", field="create", source="test", actor="test"),
        )
    except TikTokError as exc:
        assert exc.code == 40002
        assert "virtual_objective_type is not supported" in str(exc)
    else:
        raise AssertionError("Smart+ không nhận virtual_objective_type")
    assert len(api.adgroup_get(A).get("list") or []) == before
    logged = store.list_changes({"advertiser_id": A, "outcome": "error"})
    assert any(
        "40002" in str(row.get("tiktok_code") or "") and "virtual_objective_type" in str(row.get("tiktok_message") or "")
        for row in logged
    )


def test_clearing_the_manual_sales_constant_does_not_strip_smart_plus():
    saved = dict(builder.SALES_WEBSITE_CAMPAIGN)
    builder.SALES_WEBSITE_CAMPAIGN.clear()
    try:
        manual = builder.payloads(A, _website_spec())["campaign"]
        smart = builder.payloads(A, _smart_spec())["campaign"]
    finally:
        builder.SALES_WEBSITE_CAMPAIGN.update(saved)
    assert "sales_destination" not in manual
    assert "virtual_objective_type" not in manual
    assert smart["sales_destination"] == "WEBSITE"
    assert "virtual_objective_type" not in smart


def test_web_and_app_allowlist_sends_the_manual_pair(monkeypatch):
    monkeypatch.setenv("ADFLOW_WEB_AND_APP", "1")
    spec = builder.template_to_spec(
        builder.form_to_template(
            {
                "mode": "manual",
                "objective": "WEB_CONVERSIONS",
                "sales_destination": "WEB_AND_APP",
                "app_id": "app-demo-android",
                "campaign_name": "Both",
                "adgroup_name": "Nhom",
                "ad_name": "QC",
                "ad_texts": "Noi dung",
                "landing_url": "https://example.com",
                "budget_VND": "500000",
                "video_id": "v",
                "identity_mode": "custom",
                "custom_display_name": "AdFlow",
                "optimization_goal": "CONVERT",
                "billing_event": "OCPM",
                "pixel_id": "7300000000000003001",
                "pixel_mode": "single",
            }
        )
    )
    assert builder.validate(spec) == []
    body = builder.payloads(A, spec)
    assert body["campaign"]["objective_type"] == "WEB_CONVERSIONS"
    assert body["campaign"]["virtual_objective_type"] == "SALES"
    assert body["campaign"]["sales_destination"] == "WEB_AND_APP"
    assert body["adgroup"]["app_config"] == [{"app_id": "app-demo-android"}]


def test_legacy_destination_message_is_not_repeated_and_shows_on_mapping(client, app):
    spec = builder.template_to_spec(
        builder.form_to_template(
            {
                "mode": "manual",
                "objective": "WEB_CONVERSIONS",
                "sales_destination": "APP",
                "campaign_name": "App cu",
                "video_id": "v",
                "budget_VND": "500000",
            }
        )
    )
    sentence = "Đích App cần mục tiêu Bán sản phẩm + Catalog."
    assert "; ".join(builder.validate(spec)).count(sentence) == 1
    from tests.test_taothat_rc import _open_mapping, _save_template

    store = app.extensions["adflow"]["store"]
    tid = _save_template(
        store,
        mode="manual",
        objective="WEB_CONVERSIONS",
        sales_destination="APP",
        video_id="v",
        budget_VND="500000",
    )
    _token, html = _open_mapping(client, store, tid, [A])
    assert html.count(sentence) == 1


def test_presend_sales_refusal_writes_one_change_log_and_does_not_send(app):
    from bulk import ItemRunner

    store = app.extensions["adflow"]["store"]
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())
    before = len(api.campaign_get(A).get("list") or [])
    runner = ItemRunner(lambda: api, store)
    body = {
        "advertiser_id": A,
        "campaign_name": "Lech",
        "objective_type": "WEB_CONVERSIONS",
        "sales_destination": "WEBSITE",
        "budget_mode": "BUDGET_MODE_DAY",
        "budget": 500000,
        "operation_status": "DISABLE",
    }
    try:
        runner._invoke_create(api, "campaign", body, {}, "campaign_create")
    except builder.SalesPayloadError as exc:
        assert "Không gửi" in str(exc)
    else:
        raise AssertionError("payload lệch phải bị chặn trước khi gửi")
    assert len(api.campaign_get(A).get("list") or []) == before
    rows = store.list_changes({"advertiser_id": A, "outcome": "blocked_presend"})
    assert len(rows) == 1
    assert rows[0]["source"] == "refused"
    assert rows[0]["new_value"] == "no-send"
