"""QA R28: lượt thiếu cấp không được báo chưa xác nhận, và Bật lại không đụng claim của lượt sống."""

import time

from app import _magic_ok
from tests.test_qa_r18 import _box, _csrf, _spec
from tests.test_qa_r25 import A, _api, _launch, _names
from tiktok_api import TikTokAPI, TikTokError


def test_incomplete_launch_stays_failed_when_reconcile_errors(app, monkeypatch):
    monkeypatch.setenv("ADFLOW_REQUEST_TIMEOUT", "1")
    monkeypatch.setenv("ADFLOW_LATE_MARGIN", "0")
    store = app.extensions["adflow"]["store"]
    original = TikTokAPI.adgroup_create
    real_get = TikTokAPI.adgroup_get

    def lose_the_response(self, body):
        original(self, body)
        raise TikTokError("timeout", ambiguous=True)

    def adgroup_down(self, advertiser_id):
        raise TikTokError("get down", code=500)

    monkeypatch.setattr(TikTokAPI, "adgroup_create", lose_the_response)
    monkeypatch.setattr(TikTokAPI, "adgroup_get", adgroup_down)
    spec = _spec("R28GAP")
    spec["ad"]["operation_status"] = "ENABLE"
    job_id = store.create_job(
        "R28GAP",
        spec,
        [{"advertiser_id": A, "overrides": {"_item_index": 0}}],
        dry_run=False,
        launch_version="r28-gap",
    )
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    job = store.get_job(job_id)
    item = job["items"][0]
    assert item["status"] == "failed", item
    assert job["status"] == "failed"
    assert not (item.get("result") or {}).get("unconfirmed")
    assert "Không đối soát" in (item.get("error") or "")
    monkeypatch.setattr(TikTokAPI, "adgroup_get", real_get)
    api = _api(app, store)
    camps = [row for row in api.campaign_get(A).get("list") or [] if "R28GAP" in str(row.get("campaign_name") or "")]
    assert len(camps) == 1
    groups = [row for row in api.adgroup_get(A).get("list") or [] if row.get("campaign_id") == camps[0]["campaign_id"]]
    assert len(groups) == 1
    ads = [row for row in api.ad_get(A).get("list") or [] if row.get("adgroup_id") == groups[0]["adgroup_id"]]
    assert ads == []
    assert store.get_launch_claim("r28-gap", A)["status"] == "unknown"


def test_script_after_the_first_megabyte_is_rejected():
    base = _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + _box(b"mdat", b"\x00" * 8)
    payload = b"X" * 1_050_000 + b"<script>alert(1)</script>"
    started = time.perf_counter()
    assert not _magic_ok("free.mp4", base + _box(b"free", payload))
    assert not _magic_ok("udta.mp4", base + _box(b"udta", b"\xa9cmt" + payload))
    assert not _magic_ok("uuid.mp4", base + _box(b"uuid", payload))
    assert time.perf_counter() - started < 3


def test_reenable_does_not_touch_a_live_owners_campaign(app, client):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    api.campaign_status_update(A, [camp["campaign_id"]], "DISABLE")
    store.update_job_status(job["id"], "cancelled")
    store.set_setting(f"job_cancel:{job['id']}", "1")
    live_id = store.create_job(
        "R28LIVE",
        _spec("R28LIVE"),
        [{"advertiser_id": A, "overrides": {"_item_index": 0}}],
        dry_run=False,
        launch_version="r28-live",
    )
    store.transfer_claim_owner("r25", A, live_id)
    store.schedule_late_reconcile(
        "r25", A, job["id"], 0, "manual",
        {"mode": "manual", "campaign": {"campaign_name": camp["campaign_name"], "operation_status": "ENABLE"}, "adgroup": {}, "ad": {}},
        {"campaign_id": camp["campaign_id"], "adgroup_id": group["adgroup_id"], "ad_ids": [ad["ad_id"]]},
        False, 60,
    )
    page = client.post(f"/jobs/{job['id']}/reenable", data={"csrf": _csrf(client)}, follow_redirects=True)
    assert "Không có chiến dịch của lượt này" in page.get_data(as_text=True)
    assert _names(api)[0]["operation_status"] == "DISABLE"


def test_stopall_during_reenable_turns_the_object_back_off(app, client, monkeypatch):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    api.campaign_status_update(A, [camp["campaign_id"]], "DISABLE")
    store.update_job_status(job["id"], "cancelled")
    store.set_setting(f"job_cancel:{job['id']}", "1")
    store.schedule_late_reconcile(
        "r25", A, job["id"], 0, "manual",
        {"mode": "manual", "campaign": {"campaign_name": camp["campaign_name"], "operation_status": "ENABLE"}, "adgroup": {"operation_status": "ENABLE"}, "ad": {"operation_status": "ENABLE"}},
        {"campaign_id": camp["campaign_id"], "adgroup_id": group["adgroup_id"], "ad_ids": [ad["ad_id"]]},
        False, 60,
    )
    original = app.extensions["adflow"]["jobs"].runner._reenable_parents

    def halt_midway(api_client, advertiser_id, created, bodies):
        store.set_setting("launch_halt", "1")
        return original(api_client, advertiser_id, created, bodies)

    monkeypatch.setattr(app.extensions["adflow"]["jobs"].runner, "_reenable_parents", halt_midway)
    page = client.post(f"/jobs/{job['id']}/reenable", data={"csrf": _csrf(client)}, follow_redirects=True)
    assert "Đang dừng khẩn cấp" in page.get_data(as_text=True)
    assert _names(api)[0]["operation_status"] == "DISABLE"
    assert any(row["action"] == "reenable_failed" and "dừng khẩn cấp" in row["detail"] for row in store.recent_audit(10))


def test_reenable_audit_records_object_ids(app, client):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    api.campaign_status_update(A, [camp["campaign_id"]], "DISABLE")
    store.update_job_status(job["id"], "cancelled")
    store.set_setting(f"job_cancel:{job['id']}", "1")
    page = client.post(f"/jobs/{job['id']}/reenable", data={"csrf": _csrf(client)}, follow_redirects=True)
    assert "Đã bật lại" in page.get_data(as_text=True)
    detail = next(row["detail"] for row in store.recent_audit(10) if row["action"] == "reenable")
    assert camp["campaign_id"] in detail
    assert group["adgroup_id"] in detail
