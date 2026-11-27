"""QA R26: GET lỗi không xoá arm, chủ claim đã huỷ không được giữ object, và quét HTML không treo."""

import re
import time

import app as app_module
from tests.test_qa_r18 import _box, _csrf, _spec
from tests.test_qa_r25 import _api, _bodies, _launch, _names
from tiktok_api import TikTokAPI, TikTokError

A = "7200000000000002001"


def test_get_error_keeps_arm_and_does_not_mark_success(app, monkeypatch):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    api.campaign_status_update(A, [camp["campaign_id"]], "DISABLE")
    store.update_job_status(job["id"], "failed")
    store.update_item(job["items"][0]["id"], "failed", error="Không đối soát được với TikTok (HTTP 500).")
    store._write("UPDATE launch_claims SET status = 'unknown' WHERE version_id = ?", ("r25",))
    store.schedule_late_reconcile(
        "r25", A, job["id"], 0, "manual", _bodies(camp, group, ad),
        {"campaign_id": camp["campaign_id"], "adgroup_id": group["adgroup_id"], "ad_ids": [ad["ad_id"]]},
        True, 60,
    )

    def boom(self, advertiser_id):
        raise TikTokError("get down", code=500)

    monkeypatch.setattr(TikTokAPI, "campaign_get", boom)
    app.extensions["adflow"]["jobs"].reconcile_late()
    row = store.get_late_reconcile("r25", A)
    assert int(row["arm_enable"]) == 1
    assert store.get_launch_claim("r25", A)["status"] == "unknown"
    assert store.get_job(job["id"])["status"] == "failed"
    assert not any(item["action"] == "late_enable_failed" for item in store.recent_audit(20))


def test_cancelled_owner_is_handed_to_the_new_job_before_enable(app):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    store.set_setting(f"job_cancel:{job['id']}", "1")
    store.update_job_status(job["id"], "cancelled")
    bodies = _bodies(camp, group, ad, "ENABLE")
    created = {"campaign_id": camp["campaign_id"], "adgroup_id": group["adgroup_id"], "ad_ids": [ad["ad_id"]]}
    store.schedule_late_reconcile("r25", A, job["id"], 0, "manual", bodies, created, False, 60)
    new_id = store.create_job("R26NEW", _spec("R26NEW"), [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version="r25-new")
    jobs = app.extensions["adflow"]["jobs"]
    item = {"advertiser_id": A, "overrides": {"_item_index": 0}, "result": {"created": created}}
    state, _message = jobs._reconcile_before_send(item, store.get_job(new_id)["spec"], "r25", new_id)
    assert state == "done"
    claim = store.get_launch_claim("r25", A)
    assert int(claim["job_id"]) == new_id
    assert not jobs._job_cancelled(int(claim["job_id"]))
    late = store.get_late_reconcile("r25", A)
    assert int(late["job_id"]) == new_id
    assert int(late["protect_claim"]) == 1
    jobs.reconcile_late()
    camp, group, ad = _names(api)
    assert camp["operation_status"] == "ENABLE"
    assert group["operation_status"] == "ENABLE"


def test_reenable_arms_the_late_row_and_uses_its_ids(app, client):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    api.campaign_status_update(A, [camp["campaign_id"]], "DISABLE")
    store.update_job_status(job["id"], "cancelled")
    store.set_setting(f"job_cancel:{job['id']}", "1")
    store._write(
        "UPDATE launch_claims SET campaign_id = '', adgroup_id = '', ad_id = '' WHERE version_id = ?",
        ("r25",),
    )
    store.schedule_late_reconcile(
        "r25", A, job["id"], 0, "manual", _bodies(camp, group, ad, "ENABLE"),
        {"campaign_id": camp["campaign_id"], "adgroup_id": group["adgroup_id"], "ad_ids": [ad["ad_id"]]},
        False, 60,
    )
    token = _csrf(client)
    page = client.post(f"/jobs/{job['id']}/reenable", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert "Đã bật lại" in page.get_data(as_text=True)
    assert _names(api)[0]["operation_status"] == "ENABLE"
    late = store.get_late_reconcile("r25", A)
    assert int(late["protect_claim"]) == 1
    assert store.get_setting(f"reenable_state:{job['id']}") == "done"


def test_dense_window_end_reports_a_stuck_enable(app, monkeypatch):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    api.campaign_status_update(A, [camp["campaign_id"]], "DISABLE")

    def fail_enable(self, advertiser_id, ids, status):
        if status == "ENABLE":
            raise TikTokError("status 500", code=500)
        return None

    monkeypatch.setattr(TikTokAPI, "campaign_status_update", fail_enable)
    store.schedule_late_reconcile(
        "r25", A, job["id"], 0, "manual", _bodies(camp, group, ad),
        {"campaign_id": camp["campaign_id"], "adgroup_id": group["adgroup_id"], "ad_ids": [ad["ad_id"]]},
        True, 60,
    )
    store._write("UPDATE late_reconcile SET until_at = '2000-01-01 00:00:00', next_at = '' WHERE version_id = ?", ("r25",))
    app.extensions["adflow"]["jobs"].reconcile_late()
    assert any(item["action"] == "late_enable_failed" for item in store.recent_audit(20))
    assert store.get_job(job["id"])["items"][0]["status"] == "failed"
    assert store.get_late_reconcile("r25", A)["phase"] == "tail"


def test_scanner_rejects_handlers_on_unknown_tags_without_redos():
    from app import _dangerous_markup, _magic_ok

    base = _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + _box(b"mdat", b"\x00" * 8)
    assert not _magic_ok("toggle.mp4", base + _box(b"free", b"<details open ontoggle=alert(1)>"))
    assert not _magic_ok("entity.mp4", base + _box(b"free", b"&#60;script&#62;alert(1)&#60;/script&#62;"))
    xmp = b'<?xpacket begin="?"?><x:xmpmeta GCamera:MotionPhoto="1" crs:ConvertToGrayscale="0"></x:xmpmeta>'
    assert _magic_ok("xmp.mp4", _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + _box(b"uuid", xmp) + _box(b"mdat", b"\x00" * 8))
    spaces = b" " * 1_000_000
    started = time.perf_counter()
    assert _dangerous_markup(spaces) is False
    assert _dangerous_markup(b"<" + spaces) is False
    assert time.perf_counter() - started < 1
    huge = base + _box(b"udta", b"<" + b" " * 1_000_000)
    started = time.perf_counter()
    assert _magic_ok("spaces.mp4", huge) is True
    assert time.perf_counter() - started < 1
    for value in vars(app_module).values():
        if not isinstance(value, re.Pattern):
            continue
        started = time.perf_counter()
        value.search(" " * 1_000_000)
        value.search("<" + " " * 1_000_000)
        assert time.perf_counter() - started < 1


def test_failed_scan_does_not_advance_backoff(app, monkeypatch):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    store.schedule_late_reconcile(
        "r25", A, job["id"], 0, "manual", _bodies(camp, group, ad),
        {"campaign_id": camp["campaign_id"]},
        True, 60,
    )
    def boom(self, advertiser_id):
        raise TikTokError("get down", code=500)

    monkeypatch.setattr(TikTokAPI, "campaign_get", boom)
    app.extensions["adflow"]["jobs"].reconcile_late()
    assert int(store.get_late_reconcile("r25", A)["ticks"]) == 0
