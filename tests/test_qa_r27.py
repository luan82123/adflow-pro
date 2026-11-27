"""QA R27: sweeper không tắt claim vừa bàn giao, quét HTML tuyến tính, GET lỗi lùi nhịp."""

import random
import threading
import time

from app import _dangerous_markup, _magic_ok
from bulk import ItemRunner
from tests.test_qa_r18 import _box, _csrf, _spec
from tests.test_qa_r25 import _api, _bodies, _launch, _names
from tiktok_api import TikTokAPI, TikTokError

A = "7200000000000002001"


def test_disable_all_rereads_the_live_claim(app):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    store.set_setting(f"job_cancel:{job['id']}", "1")
    new_id = store.create_job("R27", _spec("R27"), [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version="r27")
    store.transfer_claim_owner("r25", A, new_id)
    store.schedule_late_reconcile(
        "r25", A, job["id"], 0, "manual", _bodies(camp, group, ad, "ENABLE"),
        {"campaign_id": "", "adgroup_id": "", "ad_ids": []},
        False, 60,
    )
    jobs = app.extensions["adflow"]["jobs"]
    notes, _live = jobs.runner._disable_marked(
        api, A, _bodies(camp, group, ad, "ENABLE"),
        {"campaign_id": "", "adgroup_id": "", "ad_ids": []},
        disable_all=True,
        guard=jobs._skip_live_claim("r25", A),
    )
    camp, group, ad = _names(api)
    assert camp["operation_status"] == "ENABLE"
    assert group["operation_status"] == "ENABLE"
    assert ad["operation_status"] == "DISABLE"
    assert not any(camp["campaign_id"] in note for note in notes)


def test_handover_arms_and_success_waits_for_enable(app, monkeypatch):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    store.set_setting(f"job_cancel:{job['id']}", "1")
    store.update_job_status(job["id"], "cancelled")
    created = {"campaign_id": camp["campaign_id"], "adgroup_id": group["adgroup_id"], "ad_ids": [ad["ad_id"]]}
    store.schedule_late_reconcile("r25", A, job["id"], 0, "manual", _bodies(camp, group, ad), created, False, 60)
    api.campaign_status_update(A, [camp["campaign_id"]], "DISABLE")
    original = TikTokAPI.campaign_status_update
    hold = {"on": True}

    def swallow_enable(self, advertiser_id, campaign_ids, status):
        if status == "ENABLE" and hold["on"]:
            return {"code": 0}
        return original(self, advertiser_id, campaign_ids, status)

    monkeypatch.setattr(TikTokAPI, "campaign_status_update", swallow_enable)
    new_id = store.create_job("R27B", _spec("R27B"), [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version="r25")
    app.extensions["adflow"]["jobs"].run_inline(new_id, confirmed=True)
    late = store.get_late_reconcile("r25", A)
    assert int(late["arm_enable"]) == 1
    assert int(late["protect_claim"]) == 1
    item = store.get_job(new_id)["items"][0]
    assert item["status"] == "failed"
    assert "đang tắt" in (item.get("error") or "")
    assert _names(api)[0]["operation_status"] == "DISABLE"
    hold["on"] = False
    store._write("UPDATE late_reconcile SET next_at = '' WHERE version_id = ?", ("r25",))
    app.extensions["adflow"]["jobs"].reconcile_late()
    assert _names(api)[0]["operation_status"] == "ENABLE"
    assert store.get_job(new_id)["items"][0]["status"] == "success"


def test_handler_scan_is_linear(app):
    started = time.perf_counter()
    assert _dangerous_markup(b"<x" * 1_000_000) is False
    assert _dangerous_markup(b"<x onload=alert(1)>") is True
    assert time.perf_counter() - started < 1
    base = _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + _box(b"mdat", b"\x00" * 8)
    assert not _magic_ok("embed.mp4", base + _box(b"free", b"\x00zz onabc=1 <embed src=x>\x00"))
    assert not _magic_ok("toggle.mp4", base + _box(b"free", b"\x00<details open ontoggle=alert(1)>\x00"))
    assert not _magic_ok("marquee.mp4", base + _box(b"free", b"\x00<marquee onstart=alert(1)>\x00"))
    assert not _magic_ok("entity.mp4", base + _box(b"free", b"\x00&#60;script&#62;alert(1)&#60;/script&#62;\x00"))
    assert _magic_ok("anchor.mp4", base + _box(b"free", b"\x00w\"gwE<a.\x00"))
    assert not _magic_ok("anchorjs.mp4", base + _box(b"free", b"\x00<a href=javascript:alert(1)>\x00"))
    blocked = 0
    rng = random.Random(20261120)
    for index in range(200):
        blob = base + _box(b"free", rng.randbytes(4096))
        if not _magic_ok(f"rand{index}.mp4", blob):
            blocked += 1
    assert blocked == 0


def test_get_errors_back_off_without_advancing_ticks(app, monkeypatch):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    store.schedule_late_reconcile("r25", A, job["id"], 0, "manual", _bodies(camp, group, ad), {"campaign_id": camp["campaign_id"]}, True, 60)
    calls = {"n": 0}

    def boom(self, advertiser_id):
        calls["n"] += 1
        raise TikTokError("get down", code=500)

    monkeypatch.setattr(TikTokAPI, "campaign_get", boom)
    jobs = app.extensions["adflow"]["jobs"]
    for _ in range(60):
        jobs.reconcile_late()
    row = store.get_late_reconcile("r25", A)
    assert int(row["ticks"]) == 0
    assert int(row["scan_fails"]) == 1
    assert calls["n"] <= 4
    store._write("UPDATE late_reconcile SET next_at = '' WHERE version_id = ?", ("r25",))
    jobs.reconcile_late()
    assert int(store.get_late_reconcile("r25", A)["scan_fails"]) == 2


def test_reenable_uses_late_ids_when_the_claim_moved(app, client):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    store.update_job_status(job["id"], "cancelled")
    store.set_setting(f"job_cancel:{job['id']}", "1")
    api.campaign_status_update(A, [camp["campaign_id"]], "DISABLE")
    other = store.create_job("R27OTHER", _spec("R27OTHER"), [{"advertiser_id": A, "overrides": {}}], dry_run=False)
    store.update_job_status(other, "cancelled")
    store.set_setting(f"job_cancel:{other}", "1")
    store._write(
        "UPDATE launch_claims SET job_id = ?, campaign_id = '', adgroup_id = '', ad_id = '' WHERE version_id = ?",
        (other, "r25"),
    )
    store.schedule_late_reconcile(
        "r25", A, job["id"], 0, "manual", _bodies(camp, group, ad, "ENABLE"),
        {"campaign_id": camp["campaign_id"], "adgroup_id": group["adgroup_id"], "ad_ids": [ad["ad_id"]]},
        False, 60,
    )
    page = client.post(f"/jobs/{job['id']}/reenable", data={"csrf": _csrf(client)}, follow_redirects=True)
    text = page.get_data(as_text=True)
    assert "Đã bật lại chiến dịch, nhóm và quảng cáo." in text
    assert "Không có chiến dịch của lượt này" not in text
    assert _names(api)[0]["operation_status"] == "ENABLE"
    assert any(row["action"] == "reenable" for row in store.recent_audit(20))

    store.schedule_late_reconcile("r25", A, job["id"], 0, "manual", _bodies(camp, group, ad), {}, False, 60)
    store._write("UPDATE launch_claims SET job_id = ? WHERE version_id = ?", (other, "r25"))
    empty = client.post(f"/jobs/{job['id']}/reenable", data={"csrf": _csrf(client)}, follow_redirects=True)
    assert "Đã giao cho đối soát trễ" in empty.get_data(as_text=True)
    assert any(row["action"] == "reenable" and "đối soát trễ" in row["detail"] for row in store.recent_audit(10))


def test_missing_claim_owner_is_not_live(app):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    store._write("UPDATE launch_claims SET job_id = 999 WHERE version_id = ? AND advertiser_id = ?", ("r25", A))
    store.schedule_late_reconcile(
        "r25", A, job["id"], 0, "manual", _bodies(camp, group, ad),
        {"campaign_id": camp["campaign_id"], "adgroup_id": group["adgroup_id"], "ad_ids": [ad["ad_id"]]},
        False, 60,
    )
    app.extensions["adflow"]["jobs"].reconcile_late()
    late = store.get_late_reconcile("r25", A)
    assert int(late["job_id"]) == job["id"]
    assert int(late["protect_claim"]) == 0


def test_app_without_scheduler_does_not_start_the_late_thread(app):
    names = {thread.name for thread in threading.enumerate()}
    assert "adflow-late" not in names
    app.extensions["adflow"]["jobs"].resume_incomplete()
    names = {thread.name for thread in threading.enumerate()}
    assert "adflow-late" not in names


def test_reenable_during_sweep_is_not_undone(app):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    api.ad_status_update(A, [ad["ad_id"]], "ENABLE")
    store.update_job_status(job["id"], "cancelled")
    store.set_setting(f"job_cancel:{job['id']}", "1")
    created = {"campaign_id": camp["campaign_id"], "adgroup_id": group["adgroup_id"], "ad_ids": [ad["ad_id"]]}
    store.schedule_late_reconcile("r25", A, job["id"], 0, "manual", _bodies(camp, group, ad, "ENABLE"), created, False, 60)
    entered = threading.Event()
    release = threading.Event()
    real_get = TikTokAPI.campaign_get

    def paused(self, advertiser_id):
        if not entered.is_set():
            entered.set()
            assert release.wait(5)
        return real_get(self, advertiser_id)

    jobs = app.extensions["adflow"]["jobs"]
    monkey_owner = {"patch": TikTokAPI.campaign_get}
    TikTokAPI.campaign_get = paused
    try:
        worker = threading.Thread(target=jobs.reconcile_late)
        worker.start()
        assert entered.wait(5)
        store.protect_late_reconcile("r25", A)
        api.campaign_status_update(A, [camp["campaign_id"]], "ENABLE")
        api.adgroup_status_update(A, [group["adgroup_id"]], "ENABLE")
        api.ad_status_update(A, [ad["ad_id"]], "ENABLE")
        release.set()
        worker.join(5)
        assert not worker.is_alive()
    finally:
        TikTokAPI.campaign_get = monkey_owner["patch"]
        release.set()
    camp, group, ad = _names(api)
    assert camp["operation_status"] == "ENABLE"
    assert group["operation_status"] == "ENABLE"
    assert ad["operation_status"] == "ENABLE"
    late = store.get_late_reconcile("r25", A)
    assert int(late["arm_enable"]) == 1
    assert int(late["protect_claim"]) == 1


def test_event_dropdown_has_vietnamese_labels(client):
    page = client.get("/campaigns/new").get_data(as_text=True)
    assert "Bấm nút" in page
    assert "Đăng ký trên web" in page
    assert "Tư vấn" in page
    # Sự kiện chưa có nhãn VN: hiện tên đọc được từ mã (bỏ ON_WEB_), không gộp chung «Sự kiện khác».
    assert "Sự kiện khác" not in page
    assert "replace(/^ON_WEB_/" in page
    prepare = client.get("/bulk/prepare")
    if prepare.status_code == 200:
        body = prepare.get_data(as_text=True)
        assert "Bấm nút" in body
        assert "Sự kiện khác" not in body


def test_owns_failure_is_unconfirmed_not_failed(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]

    def boom(self, advertiser_id, created):
        raise TikTokError("get down", code=500)

    monkeypatch.setattr(ItemRunner, "owns", boom)
    spec = _spec("R27OWN")
    spec["ad"]["operation_status"] = "ENABLE"
    job_id = store.create_job("R27OWN", spec, [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version="r27own")
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    item = store.get_job(job_id)["items"][0]
    assert item["status"] == "success", item.get("error")
    assert item["result"].get("unconfirmed") is True
    assert "chưa xác nhận" in (item["result"].get("warning") or "")
    claim = store.get_launch_claim("r27own", A)
    assert claim["status"] == "unknown"
    assert claim["campaign_id"]
    camp = next(row for row in _api(app, store).campaign_get(A).get("list") or [] if row.get("campaign_id") == claim["campaign_id"])
    assert camp["operation_status"] == "ENABLE"
    body = client.get(f"/api/jobs/{job_id}").get_json()
    assert body["items"][0]["status"] == "unconfirmed"
