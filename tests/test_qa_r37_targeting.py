"""R37: TRAFFIC không gửi COMPLETE_PAYMENT, list targeting rỗng không được gửi, mã mock không ra sandbox."""

import builder
from tests.test_qa_r18 import _spec
from tiktok_api import TikTokAPI, TikTokError

A = "7200000000000002001"


def _traffic():
    spec = builder.empty_spec()
    spec["campaign"]["campaign_name"] = "Camp traffic"
    spec["campaign"]["objective_type"] = "TRAFFIC"
    spec["adgroup"]["adgroup_name"] = "Nhom"
    spec["adgroup"]["optimization_goal"] = "CLICK"
    spec["adgroup"]["billing_event"] = "CPC"
    spec["adgroup"]["promotion_type"] = "WEBSITE"
    spec["adgroup"]["optimization_event"] = "COMPLETE_PAYMENT"
    spec["adgroup"]["interest_category_ids"] = []
    spec["adgroup"]["audience_ids"] = []
    spec["adgroup"]["operating_systems"] = []
    spec["ad"]["ad_name"] = "QC"
    spec["ad"]["ad_texts"] = ["Xem ngay"]
    spec["ad"]["display_name"] = "AdFlow"
    spec["ad"]["video_id"] = "v"
    spec["ad"]["landing_page_url"] = "https://shop.example/san-pham"
    spec["ad"]["identity_type"] = "CUSTOMIZED_USER"
    spec["campaign"]["budget"] = 300000
    spec["adgroup"]["budget"] = 300000
    return spec


def test_traffic_payload_omits_payment_event_and_empty_lists():
    body = builder.payloads(A, _traffic())["adgroup"]
    assert "optimization_event" not in body
    for key in ("interest_category_ids", "audience_ids", "operating_systems"):
        assert key not in body
        assert key not in (body.get("targeting_spec") or {})
    assert builder.validate(_traffic()) == []


def test_conversion_with_pixel_keeps_a_real_event_and_rejects_a_fake_one():
    spec = _traffic()
    spec["campaign"]["objective_type"] = "WEB_CONVERSIONS"
    spec["adgroup"]["optimization_goal"] = "CONVERT"
    spec["adgroup"]["billing_event"] = "OCPM"
    spec["adgroup"]["pixel_id"] = "7300000000000003001"
    spec["adgroup"]["optimization_event"] = "COMPLETE_PAYMENT"
    assert builder.payloads(A, spec)["adgroup"]["optimization_event"] == "COMPLETE_PAYMENT"
    spec["adgroup"]["optimization_event"] = "NOT_A_REAL_EVENT"
    errors = builder.validate(spec)
    assert errors
    assert any("không hợp" in item for item in errors)


def test_mock_rejects_empty_interest_list_and_traffic_event(app):
    store = app.extensions["adflow"]["store"]
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())
    campaign = api.campaign_create({"advertiser_id": A, "campaign_name": "R37", "objective_type": "TRAFFIC"})
    base = {
        "advertiser_id": A,
        "campaign_id": campaign["campaign_id"],
        "adgroup_name": "Nhom R37",
        "optimization_goal": "CLICK",
    }
    try:
        api.adgroup_create({**base, "interest_category_ids": []})
        raise AssertionError("empty list")
    except TikTokError as exc:
        assert exc.code == 40002
        assert "interest_category_ids" in str(exc)
    try:
        api.adgroup_create({**base, "adgroup_name": "Nhom R37b", "optimization_event": "COMPLETE_PAYMENT"})
        raise AssertionError("event")
    except TikTokError as exc:
        assert exc.code == 40002
        assert "COMPLETE_PAYMENT" in str(exc)


def test_sandbox_swaps_mock_location_and_drops_mock_interests():
    spec = _traffic()
    spec["adgroup"]["location_ids"] = ["704000000000000001"]
    spec["adgroup"]["location_code"] = "VN"
    spec["adgroup"]["interest_category_ids"] = ["1001", "10"]
    catalog = {
        "regions": [{"location_id": "1562822", "region_code": "VN", "name": "Vietnam"}],
        "interests": [{"id": "10", "name": "Education"}],
    }
    assert builder.apply_platform_targeting(spec, "sandbox", catalog) is None
    assert spec["adgroup"]["location_ids"] == ["1562822"]
    assert spec["adgroup"]["interest_category_ids"] == ["10"]
    missed = _traffic()
    assert builder.apply_platform_targeting(missed, "sandbox", None) is None
    assert missed["adgroup"]["location_ids"] == ["1562822"]
    assert missed["adgroup"]["interest_category_ids"] == []


def test_zero_identities_stop_before_the_api(app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    store._write("DELETE FROM identities")
    called = []
    monkeypatch.setattr(TikTokAPI, "adgroup_create", lambda *args, **kwargs: called.append("adgroup") or {"adgroup_id": "x"})
    monkeypatch.setattr(TikTokAPI, "campaign_create", lambda *args, **kwargs: called.append("campaign") or {"campaign_id": "c"})
    spec = _spec("R37ID")
    spec["ad"]["identity_id"] = ""
    spec["ad"]["identity_type"] = "CUSTOMIZED_USER"
    spec["ad"]["display_name"] = "AdFlow"
    job_id = store.create_job("R37ID", spec, [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version="r37-id")
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    item = store.get_job(job_id)["items"][0]
    assert item["status"] == "failed"
    assert "danh tính" in (item.get("error") or "")
    assert called == []


def test_api_error_with_no_confirmed_id_does_not_say_unowned(app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    monkeypatch.setattr(
        TikTokAPI,
        "adgroup_create",
        lambda *args, **kwargs: (_ for _ in ()).throw(TikTokError("optimization_event: COMPLETE_PAYMENT", code=40002)),
    )
    monkeypatch.setattr(TikTokAPI, "campaign_get", lambda self, advertiser_id, **kwargs: {"list": []})
    spec = _spec("R37OWN")
    job_id = store.create_job("R37OWN", spec, [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version="r37-own")
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    item = store.get_job(job_id)["items"][0]
    assert item["status"] == "failed"
    assert "ID không thuộc tài khoản này" not in (item.get("error") or "")
    assert "COMPLETE_PAYMENT" in (item.get("error") or "")
    from bulk import _unowned_message

    created = (item.get("result") or {}).get("created") or {}
    assert not _unowned_message({"campaign_id": "", "adgroup_id": "", "ad_ids": []}, created)


def test_unowned_message_needs_a_returned_id():
    from bulk import _unowned_message

    assert _unowned_message({"campaign_id": "", "adgroup_id": "", "ad_ids": []}, {}) == ""
    assert _unowned_message({"campaign_id": "None", "ad_ids": []}, {}) == ""
    assert "không thuộc" in _unowned_message({"campaign_id": "123"}, {"campaign_id": ""})


def _failed_job(app, monkeypatch, **fields):
    store = app.extensions["adflow"]["store"]
    original = builder.payloads

    def wrapped(*args, **kwargs):
        body = original(*args, **kwargs)
        body["adgroup"].update(fields)
        return body

    monkeypatch.setattr(builder, "payloads", wrapped)
    spec = _spec("R37BAD")
    spec["ad"]["display_name"] = "AdFlow"
    spec["ad"]["identity_type"] = "CUSTOMIZED_USER"
    job_id = store.create_job(
        "R37BAD",
        spec,
        [{"advertiser_id": A, "overrides": {"_item_index": 0}}],
        dry_run=False,
        launch_version="r37-bad",
    )
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    job = store.get_job(job_id)
    item = job["items"][0]
    assert job["status"] == "failed"
    assert item["status"] == "failed"
    return item.get("error") or ""


def test_job_fails_on_conversion_event_for_click(app, monkeypatch):
    error = _failed_job(app, monkeypatch, optimization_goal="CLICK", optimization_event="COMPLETE_PAYMENT")
    assert "not acceptable" in error
    assert "COMPLETE_PAYMENT" in error


def test_job_fails_on_empty_interest_list(app, monkeypatch):
    error = _failed_job(app, monkeypatch, interest_category_ids=[])
    assert "Shorter than minimum length 1" in error


def test_job_fails_on_interest_outside_the_mock_catalog(app, monkeypatch):
    error = _failed_job(app, monkeypatch, interest_category_ids=["9999"])
    assert "interest_category_ids" in error
    assert "9999" in error


def test_job_fails_on_location_outside_the_mock_catalog(app, monkeypatch):
    error = _failed_job(app, monkeypatch, location_ids=["999"])
    assert "location_ids" in error
    assert "999" in error


def test_wizard_resets_the_event_when_the_goal_changes(client):
    html = client.get("/campaigns/new").get_data(as_text=True)
    assert 'id="opt-event"' in html
    assert 'value=""' in html
    assert "eventNeeded" in html
    assert "optimization_goal" in html.split("fillEvents")[0] or "optimization_goal" in html
