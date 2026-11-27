"""QA R25: quét trễ không tắt claim đã được nhận lại, và bật đúng cấp mẫu chọn."""

import os

import builder
from app import _magic_ok
from bulk import _late_window, _sweep_delay
from tests.test_qa_r18 import _box, _csrf, _spec
from tiktok_api import TikTokAPI, TikTokError

A = "7200000000000002001"


def _api(app, store):
    return TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())


def _launch(app):
    store = app.extensions["adflow"]["store"]
    spec = _spec("R25")
    spec["ad"]["operation_status"] = "DISABLE"
    job_id = store.create_job(
        "R25",
        spec,
        [{"advertiser_id": A, "overrides": {"_item_index": 0}}],
        dry_run=False,
        launch_version="r25",
    )
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    job = store.get_job(job_id)
    assert job["status"] == "success", job["items"][0].get("error")
    return store, job


def _names(api):
    camp = next(row for row in api.campaign_get(A).get("list") or [] if "R25" in str(row.get("campaign_name") or ""))
    group = next(row for row in api.adgroup_get(A).get("list") or [] if row.get("campaign_id") == camp["campaign_id"])
    ad = next(row for row in api.ad_get(A).get("list") or [] if row.get("adgroup_id") == group["adgroup_id"])
    return camp, group, ad


def _bodies(camp, group, ad, ad_status="DISABLE"):
    return {
        "mode": "manual",
        "campaign": {"campaign_name": camp["campaign_name"], "operation_status": "ENABLE"},
        "adgroup": {"adgroup_name": group["adgroup_name"], "operation_status": "ENABLE"},
        "ad": {"ad_name": ad["ad_name"], "operation_status": ad_status},
    }


def test_new_owner_is_not_disabled_by_the_cancelled_row(app):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    store.set_setting(f"job_cancel:{job['id']}", "1")
    store.schedule_late_reconcile("r25", A, job["id"], 0, "manual", _bodies(camp, group, ad), {"campaign_id": camp["campaign_id"], "adgroup_id": group["adgroup_id"], "ad_ids": [ad["ad_id"]]}, True, 60)
    owner = store.create_job("R25LIVE", _spec("R25LIVE"), [{"advertiser_id": A, "overrides": {}}], dry_run=False)
    store._write("UPDATE launch_claims SET job_id = ? WHERE version_id = ? AND advertiser_id = ?", (owner, "r25", A))
    app.extensions["adflow"]["jobs"].reconcile_late()
    camp, group, ad = _names(api)
    assert camp["operation_status"] == "ENABLE"
    assert group["operation_status"] == "ENABLE"
    row = store._one("SELECT job_id, protect_claim FROM late_reconcile WHERE version_id = ?", ("r25",))
    assert int(row["job_id"]) == owner
    assert int(row["protect_claim"]) == 1


def test_reenable_protects_the_claim_from_the_old_sweep(app, client):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    store.update_job_status(job["id"], "cancelled")
    store.set_setting(f"job_cancel:{job['id']}", "1")
    store.schedule_late_reconcile("r25", A, job["id"], 0, "manual", _bodies(camp, group, ad, "ENABLE"), {"campaign_id": camp["campaign_id"], "adgroup_id": group["adgroup_id"], "ad_ids": [ad["ad_id"]]}, False, 60)
    api.campaign_status_update(A, [camp["campaign_id"]], "DISABLE")
    api.adgroup_status_update(A, [group["adgroup_id"]], "DISABLE")
    token = _csrf(client)
    turned = client.post(f"/jobs/{job['id']}/reenable", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert "Đã bật lại" in turned.get_data(as_text=True)
    app.extensions["adflow"]["jobs"].reconcile_late()
    camp, group, _ad = _names(api)
    assert camp["operation_status"] == "ENABLE"
    assert group["operation_status"] == "ENABLE"
    assert int(store._one("SELECT protect_claim FROM late_reconcile WHERE version_id = ?", ("r25",))["protect_claim"]) == 1


def test_enable_failure_is_retried_and_a_dead_duplicate_does_not_block_it(app, monkeypatch):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    api.campaign_status_update(A, [camp["campaign_id"]], "DISABLE")
    bodies = _bodies(camp, group, ad)
    created = {"campaign_id": camp["campaign_id"], "adgroup_id": group["adgroup_id"], "ad_ids": [ad["ad_id"]]}
    store.schedule_late_reconcile("r25", A, job["id"], 0, "manual", bodies, created, True, 60)
    original = TikTokAPI.campaign_status_update
    state = {"n": 0}

    def flaky(self, advertiser_id, ids, status):
        if status == "ENABLE":
            state["n"] += 1
            if state["n"] <= 2:
                raise TikTokError("status 500", code=500)
        return original(self, advertiser_id, ids, status)

    monkeypatch.setattr(TikTokAPI, "campaign_status_update", flaky)
    jobs = app.extensions["adflow"]["jobs"]
    jobs.reconcile_late()
    assert _names(api)[0]["operation_status"] == "DISABLE"
    assert int(store._one("SELECT arm_enable FROM late_reconcile WHERE version_id = ?", ("r25",))["arm_enable"]) == 1
    store._write("UPDATE late_reconcile SET next_at = '' WHERE version_id = ?", ("r25",))
    jobs.reconcile_late()
    assert _names(api)[0]["operation_status"] == "ENABLE"

    extra = api.campaign_create({"advertiser_id": A, "campaign_name": camp["campaign_name"], "objective_type": "TRAFFIC", "operation_status": "DISABLE"})
    api.campaign_status_update(A, [camp["campaign_id"]], "DISABLE")
    store.schedule_late_reconcile("r25", A, job["id"], 0, "manual", bodies, created, True, 60)
    jobs.reconcile_late()
    rows = [row for row in api.campaign_get(A).get("list") or [] if row.get("campaign_name") == camp["campaign_name"]]
    kept = next(row for row in rows if row["campaign_id"] == camp["campaign_id"])
    other = next(row for row in rows if row["campaign_id"] == extra["campaign_id"])
    assert kept["operation_status"] == "ENABLE"
    assert other["operation_status"] == "DISABLE"


def test_reenable_leaves_a_disabled_ad_disabled(app):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    assert ad["operation_status"] == "DISABLE"
    api.campaign_status_update(A, [camp["campaign_id"]], "DISABLE")
    api.adgroup_status_update(A, [group["adgroup_id"]], "DISABLE")
    bodies = job["items"][0]["result"]["payloads"]
    note = app.extensions["adflow"]["jobs"].runner._reenable_parents(api, A, {"campaign_id": camp["campaign_id"], "adgroup_id": group["adgroup_id"], "ad_ids": [ad["ad_id"]]}, bodies)
    assert note is None
    camp, group, ad = _names(api)
    assert camp["operation_status"] == "ENABLE"
    assert group["operation_status"] == "ENABLE"
    assert ad["operation_status"] == "DISABLE"


def test_sweep_audits_only_when_status_changes_and_backs_off(app, monkeypatch):
    monkeypatch.delenv("ADFLOW_LATE_SWEEP_INTERVAL", raising=False)
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    extra = api.campaign_create({"advertiser_id": A, "campaign_name": camp["campaign_name"], "objective_type": "TRAFFIC", "operation_status": "ENABLE"})
    store.schedule_late_reconcile("r25", A, job["id"], 0, "manual", _bodies(camp, group, ad), {"campaign_id": camp["campaign_id"], "adgroup_id": group["adgroup_id"], "ad_ids": [ad["ad_id"]]}, False, 60)
    jobs = app.extensions["adflow"]["jobs"]
    before = len([row for row in store.recent_audit(50) if row["action"] == "late_duplicate_disabled"])
    jobs.reconcile_late()
    after = [row for row in store.recent_audit(50) if row["action"] == "late_duplicate_disabled"]
    assert len(after) == before + 1
    assert next(row for row in api.campaign_get(A).get("list") or [] if row["campaign_id"] == extra["campaign_id"])["operation_status"] == "DISABLE"
    assert store.due_late_reconcile() == []
    store._write("UPDATE late_reconcile SET next_at = '' WHERE version_id = ?", ("r25",))
    jobs.reconcile_late()
    again = [row for row in store.recent_audit(50) if row["action"] == "late_duplicate_disabled"]
    assert len(again) == len(after)


def test_expired_window_keeps_an_hourly_tail_that_still_disables(app):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    store.schedule_late_reconcile("r25", A, job["id"], 0, "manual", _bodies(camp, group, ad), {"campaign_id": camp["campaign_id"], "adgroup_id": group["adgroup_id"], "ad_ids": [ad["ad_id"]]}, False, 60)
    store._write("UPDATE late_reconcile SET until_at = '2000-01-01 00:00:00', next_at = '' WHERE version_id = ?", ("r25",))
    jobs = app.extensions["adflow"]["jobs"]
    jobs.reconcile_late()
    row = store._one("SELECT phase FROM late_reconcile WHERE version_id = ?", ("r25",))
    assert row["phase"] == "tail"
    extra = api.campaign_create({"advertiser_id": A, "campaign_name": camp["campaign_name"], "objective_type": "TRAFFIC", "operation_status": "ENABLE"})
    store._write("UPDATE late_reconcile SET next_at = '' WHERE version_id = ?", ("r25",))
    jobs.reconcile_late()
    assert next(item for item in api.campaign_get(A).get("list") or [] if item["campaign_id"] == extra["campaign_id"])["operation_status"] == "DISABLE"


def test_lead_website_pixel_is_required_in_the_ui_and_the_builder(client):
    assert builder.pixel_requirement("LEAD_GENERATION", "EXTERNAL_WEBSITE") == "required"
    assert builder.pixel_requirement("LEAD_GENERATION", "") == "optional"
    page = client.get("/campaigns/new").get_data(as_text=True)
    assert '"EXTERNAL_WEBSITE": "required"' in page
    spec = builder.empty_spec()
    spec["campaign"]["objective_type"] = "LEAD_GENERATION"
    spec["campaign"]["campaign_name"] = "Lead web"
    spec["adgroup"]["promotion_target_type"] = "EXTERNAL_WEBSITE"
    spec["adgroup"]["optimization_goal"] = "CONVERT"
    assert any("cần pixel" in item for item in builder.validate(spec))


def test_real_xmp_passes_and_short_dangerous_tags_do_not():
    xmp = (
        b'<?xpacket begin="?" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF>'
        b'<rdf:Description GCamera:MotionPhoto="1" crs:ConvertToGrayscale="False" xmlns:Container="http://ns.google.com/photos/1.0/container/"/>'
        b"</rdf:RDF></x:xmpmeta><?xpacket end=\"w\"?>"
    )
    app1 = b"http://ns.adobe.com/xap/1.0/\x00" + xmp
    jpeg = b"\xff\xd8\xff\xe1" + (2 + len(app1)).to_bytes(2, "big") + app1 + b"\xff\xd9"
    assert _magic_ok("pixel.jpg", jpeg)
    base = _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + _box(b"mdat", b"\x00" * 8)
    assert _magic_ok("pixel.mp4", _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + _box(b"uuid", xmp) + _box(b"mdat", b"\x00" * 8))
    assert not _magic_ok("xsl.mp4", base + _box(b"free", b'<?xml-stylesheet type="text/xsl" href="javascript:x"?>'))
    assert not _magic_ok("btn.mp4", base + _box(b"free", b'<button formaction="javascript:alert(1)">'))
    assert not _magic_ok("ns.mp4", base + _box(b"free", b'<h:script xmlns:h="http://www.w3.org/1999/xhtml">'))
    assert not _magic_ok("ent.mp4", base + _box(b"free", b"jav&#x0A;ascript:alert(1)"))
    assert not _magic_ok("embed.mp4", base + _box(b"free", os.urandom(3) + b"<embed src=//e>" + os.urandom(3)))
    blocked = 0
    for _ in range(40):
        blob = base + _box(b"free", os.urandom(4096))
        if not _magic_ok("rand.mp4", blob):
            blocked += 1
    assert blocked == 0


def test_late_window_and_sweep_interval_are_capped(monkeypatch):
    monkeypatch.setenv("ADFLOW_LATE_RECONCILE_FOR", "999999")
    assert _late_window() == 7200
    monkeypatch.setenv("ADFLOW_LATE_RECONCILE_FOR", "nan")
    assert _late_window() == 1800
    monkeypatch.setenv("ADFLOW_LATE_SWEEP_INTERVAL", "9999")
    assert _sweep_delay({}) == 300
    monkeypatch.delenv("ADFLOW_LATE_SWEEP_INTERVAL")
    assert _sweep_delay({"phase": "dense", "ticks": 0}) == 1
    assert _sweep_delay({"phase": "dense", "ticks": 5}) == 5
    assert _sweep_delay({"phase": "dense", "ticks": 20}) == 30
    assert _sweep_delay({"phase": "dense", "ticks": 40}) == 60
    assert _sweep_delay({"phase": "tail", "ticks": 1}) == 300
    assert _sweep_delay({"phase": "tail", "opened_at": "2000-01-01 00:00:00"}) == 3600
