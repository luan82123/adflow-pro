"""QA R22: request tới muộn không được tạo trùng, và các chỗ UI còn lệch."""

import io
import os
import threading
import time

import pytest

import builder
from tests.test_qa_r18 import MP4, _box, _csrf, _spec
from tiktok_api import TikTokAPI, TikTokError

A = "7200000000000002001"
B = "7200000000000002002"


def _api(app, store):
    return TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())


def _wait(store, job_id, seconds=8):
    deadline = time.time() + seconds
    while time.time() < deadline:
        job = store.get_job(job_id)
        if job and job["status"] in ("success", "failed", "partial", "stopped", "cancelled"):
            return job
        time.sleep(0.05)
    return store.get_job(job_id)


def _rows(api, kind, advertiser, name):
    getter = {"campaign": api.campaign_get, "adgroup": api.adgroup_get, "ad": api.ad_get}[kind]
    key = {"campaign": "campaign_name", "adgroup": "adgroup_name", "ad": "ad_name"}[kind]
    return [row for row in (getter(advertiser).get("list") or []) if name in str(row.get(key) or "")]


def _launch(client, store, token, name):
    store.save_wizard_draft(name, _spec(name), name, "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = name
        sess["csrf"] = token
        sess["wizard_template_name"] = "Mẫu " + name
    dry = client.post("/bulk", data={"csrf": token, "enabled": A, "dry_run": "1"}, follow_redirects=False)
    dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, dry_id)["status"] == "success"
    real = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    return dry_id, int(real.headers["Location"].rstrip("/").split("/")[-1])


@pytest.mark.parametrize("kind", ["campaign", "adgroup", "ad"])
def test_live_worker_past_the_wait_does_not_get_a_second_create(client, app, monkeypatch, kind):
    monkeypatch.setenv("ADFLOW_INFLIGHT_WAIT", "0.3")
    monkeypatch.setenv("ADFLOW_HEARTBEAT_STALE", "2")
    monkeypatch.setenv("ADFLOW_MOCK_DEDUPE", "0")
    store = app.extensions["adflow"]["store"]
    token = _csrf(client)
    started = threading.Event()
    method = {"campaign": "campaign_create", "adgroup": "adgroup_create", "ad": "ad_create"}[kind]
    original = getattr(TikTokAPI, method)

    def slow(self, body):
        started.set()
        time.sleep(0.8)
        return original(self, body)

    monkeypatch.setattr(TikTokAPI, method, slow)
    dry_id, real_id = _launch(client, store, token, "R22DRIP")
    assert started.wait(3)
    client.post(f"/jobs/{real_id}/cancel", data={"csrf": token, "guard_confirm": "1"})
    follow = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    follow_id = int(follow.headers["Location"].rstrip("/").split("/")[-1])
    follow_job = _wait(store, follow_id)
    assert follow_job["items"][0]["status"] == "failed"
    assert "Worker cũ" in (follow_job["items"][0].get("error") or "")
    time.sleep(1.0)
    api = _api(app, store)
    assert len(_rows(api, "campaign", A, "R22DRIP")) == 1


@pytest.mark.parametrize("kind", ["campaign", "adgroup", "ad"])
def test_late_create_after_a_dead_worker_is_adopted(app, monkeypatch, kind):
    """Heartbeat đã chết: chờ hết cửa sổ timeout rồi nhận object tới muộn, không tạo thêm."""
    monkeypatch.setenv("ADFLOW_REQUEST_TIMEOUT", "0.25")
    monkeypatch.setenv("ADFLOW_LATE_MARGIN", "0.2")
    monkeypatch.setenv("ADFLOW_HEARTBEAT_STALE", "0.05")
    monkeypatch.setenv("ADFLOW_MOCK_DEDUPE", "0")
    store = app.extensions["adflow"]["store"]
    spec = _spec("R22LATE" + kind)
    spec["ad"]["image_id"] = "img-r22"
    version = "r22-late-" + kind
    item = {"advertiser_id": A, "bc_id": "", "overrides": {"_item_index": 0}}
    runner = app.extensions["adflow"]["jobs"].runner
    merged = runner._name_spec(builder.merge(spec, item["overrides"]), item)
    from bulk import _stamp_bodies

    bodies = _stamp_bodies(builder.payloads(A, merged, run_key=f"{version}:{A}:0"), version, A, 0)
    api = _api(app, store)
    parent = {}
    if kind != "campaign":
        parent = api.campaign_create(bodies["campaign"])
    if kind == "ad":
        group_body = dict(bodies["adgroup"])
        group_body["campaign_id"] = parent["campaign_id"]
        parent_group = api.adgroup_create(group_body)
    late = (time.strftime("%Y-%m-%d %H:%M:%S.") + f"{int((time.time() + 0.45) % 1 * 1000000):06d}")
    from datetime import datetime, timedelta

    late = (datetime.now() + timedelta(seconds=0.45)).strftime("%Y-%m-%d %H:%M:%S.%f")
    old = (datetime.now() - timedelta(seconds=2)).strftime("%Y-%m-%d %H:%M:%S.%f")
    store._write(
        "INSERT INTO launch_claims (version_id, advertiser_id, status, job_id, campaign_id, adgroup_id, ad_id, updated_at, inflight_job, heartbeat_at, late_until) "
        "VALUES (?, ?, 'unknown', 99, ?, ?, '', ?, 99, ?, ?)",
        (
            version,
            A,
            parent.get("campaign_id", ""),
            parent_group["adgroup_id"] if kind == "ad" else "",
            old,
            old,
            late,
        ),
    )

    def land():
        time.sleep(0.2)
        if kind == "campaign":
            api.campaign_create(bodies["campaign"])
        elif kind == "adgroup":
            group_body = dict(bodies["adgroup"])
            group_body["campaign_id"] = parent["campaign_id"]
            api.adgroup_create(group_body)
        else:
            ad_body = dict(bodies["ad"])
            ad_body["adgroup_id"] = parent_group["adgroup_id"]
            api.ad_create(ad_body)

    threading.Thread(target=land, daemon=True).start()
    state, message = app.extensions["adflow"]["jobs"]._reconcile_before_send(item, spec, version, 2)
    assert state != "error", message
    created = (item.get("result") or {}).get("created") or {}
    assert created.get({"campaign": "campaign_id", "adgroup": "adgroup_id", "ad": "ad_ids"}[kind])
    assert len(_rows(api, "campaign", A, "R22LATE" + kind)) == 1


def test_lost_claim_disables_the_object_and_writes_audit(client, app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    token = _csrf(client)
    started = threading.Event()
    original = TikTokAPI.campaign_create

    def slow(self, body):
        if "R22CAS" in str(body.get("campaign_name") or ""):
            started.set()
            time.sleep(0.25)
            version = store.get_setting("job_version:" + str(store.list_jobs()[0]["id"]))
            store._write("UPDATE launch_claims SET job_id = 999999 WHERE version_id = ?", (version,))
        return original(self, body)

    monkeypatch.setattr(TikTokAPI, "campaign_create", slow)
    _dry, real_id = _launch(client, store, token, "R22CAS")
    assert started.wait(3)
    _wait(store, real_id)
    camp = _rows(_api(app, store), "campaign", A, "R22CAS")[0]
    assert camp["operation_status"] == "DISABLE"
    assert any(row["action"] == "orphan_disabled" for row in store.recent_audit(20))


def test_sweep_disables_extra_marker_objects(app):
    store = app.extensions["adflow"]["store"]
    spec = _spec("R22SWEEP")
    job_id = store.create_job("R22SWEEP", spec, [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version="r22-sweep")
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    assert store.get_job(job_id)["status"] == "success"
    api = _api(app, store)
    kept = _rows(api, "campaign", A, "R22SWEEP")[0]
    extra = api.campaign_create(
        {
            "advertiser_id": A,
            "campaign_name": kept["campaign_name"],
            "objective_type": "TRAFFIC",
            "operation_status": "ENABLE",
            "request_id": "r22-sweep-extra",
        }
    )
    runner = app.extensions["adflow"]["jobs"].runner
    item = store.get_job(job_id)["items"][0]
    warnings = runner._sweep_extras(api, A, item["result"]["payloads"], item["result"]["created"])
    assert warnings
    statuses = {row["campaign_id"]: row["operation_status"] for row in _rows(api, "campaign", A, "R22SWEEP")}
    assert statuses[kept["campaign_id"]] == "ENABLE"
    assert statuses[extra["campaign_id"]] == "DISABLE"


def test_dry_run_does_not_upload_or_bind(app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    calls = []
    monkeypatch.setattr(TikTokAPI, "upload_video", lambda *args, **kwargs: calls.append("file") or {"video_id": "x"})
    monkeypatch.setattr(TikTokAPI, "upload_video_by_id", lambda *args, **kwargs: calls.append("bind") or {"video_id": "y"})
    spec = _spec("R22DRY")
    job_id = store.create_job("R22DRY", spec, [{"advertiser_id": A, "overrides": {"_item_index": 0}}, {"advertiser_id": B, "overrides": {"_item_index": 1}}], dry_run=True)
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    assert store.get_job(job_id)["status"] == "success", store.get_job(job_id)["items"][0].get("error")
    assert calls == []


def test_reenable_respects_state_halt_owner_and_template(client, app):
    store = app.extensions["adflow"]["store"]
    spec = _spec("R22RE")
    spec["ad"]["operation_status"] = "ENABLE"
    job_id = store.create_job("R22RE", spec, [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version="r22-re")
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    claim = store.get_launch_claim("r22-re", A)
    api = _api(app, store)
    api.campaign_status_update(A, [claim["campaign_id"]], "DISABLE")
    token = _csrf(client)
    page = client.get(f"/jobs/{job_id}").get_data(as_text=True)
    assert ">Bật lại</button>" not in page
    assert "Bật lại chỉ hiện với quản trị" not in page
    stayed = client.post(f"/jobs/{job_id}/reenable", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert "Chỉ bật lại" in stayed.get_data(as_text=True)
    assert _rows(api, "campaign", A, "R22RE")[0]["operation_status"] == "DISABLE"
    store.update_job_status(job_id, "cancelled")
    store.set_setting("launch_halt", "1")
    halted = client.get(f"/jobs/{job_id}").get_data(as_text=True)
    assert ">Bật lại</button>" not in halted
    blocked = client.post(f"/jobs/{job_id}/reenable", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert "dừng khẩn cấp" in blocked.get_data(as_text=True).lower() or "Không bật lại" in blocked.get_data(as_text=True)
    assert _rows(api, "campaign", A, "R22RE")[0]["operation_status"] == "DISABLE"
    store.set_setting("launch_halt", "0")
    spec["campaign"]["operation_status"] = "DISABLE"
    store._write("UPDATE jobs SET spec_json = ? WHERE id = ?", (__import__("json").dumps(spec), job_id))
    off = client.post(f"/jobs/{job_id}/reenable", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert "Mẫu chọn tắt" in off.get_data(as_text=True)
    store._write("UPDATE launch_claims SET job_id = 4242 WHERE version_id = ? AND advertiser_id = ?", ("r22-re", A))
    spec["campaign"]["operation_status"] = "ENABLE"
    store._write("UPDATE jobs SET spec_json = ? WHERE id = ?", (__import__("json").dumps(spec), job_id))
    skipped = client.post(f"/jobs/{job_id}/reenable", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert "Không có chiến dịch của lượt này" in skipped.get_data(as_text=True)
    assert _rows(api, "campaign", A, "R22RE")[0]["operation_status"] == "DISABLE"


def test_account_pixel_is_used_and_foreign_pixel_is_explained(app):
    store = app.extensions["adflow"]["store"]
    pixels = store.list_pixels()
    hcm = next(row for row in pixels if "HCM" in (row.get("name") or ""))
    spec = _spec("R22PIX")
    spec["campaign"]["objective_type"] = "WEB_CONVERSIONS"
    spec["adgroup"]["optimization_goal"] = "CONVERT"
    spec["adgroup"]["billing_event"] = "OCPM"
    spec["adgroup"]["optimization_event"] = "COMPLETE_PAYMENT"
    spec["adgroup"]["pixel_id"] = hcm["pixel_id"]
    hanoi = {"advertiser_id": A, "currency": "VND"}
    ready = builder.precheck_row(spec, hanoi, pixels, [])
    assert not any("không thuộc" in item or "pixel hợp lệ" in item for item in ready["errors"])
    local = builder.pixels_for_account(pixels, A)
    assert local and local[0]["pixel_id"] != hcm["pixel_id"]
    empty = {"advertiser_id": "7200000000000002099", "currency": "VND"}
    blocked = builder.precheck_row(spec, empty, pixels, [])
    assert any("không thuộc TK này" in item and "HCM" in item for item in blocked["errors"])


def test_names_library_and_template_stamp(client, app):
    store = app.extensions["adflow"]["store"]
    token = _csrf(client, "/wizard")
    first = client.post("/creatives/upload", data={"csrf": token, "file": (io.BytesIO(MP4), "once.mp4")}, follow_redirects=False)
    assert first.status_code == 302
    assert first.headers["Location"].endswith("/creatives")
    stayed = client.get(first.headers["Location"])
    assert "Đã tải video" in stayed.get_data(as_text=True)
    again = client.post("/creatives/upload", data={"csrf": token, "file": (io.BytesIO(MP4), "once-again.mp4")}, follow_redirects=True)
    assert "đã có trong thư viện" in again.get_data(as_text=True)
    assert len(store.list_media()) == 1
    library = client.get("/creatives")
    assert library.status_code == 200
    assert "Thư viện" in library.get_data(as_text=True)
    assert "once.mp4" in library.get_data(as_text=True)
    nav = client.get("/accounts").get_data(as_text=True)
    assert "Thư viện" in nav
    saved = store.save_template("Cũ", {"campaign_name": "A"})
    before = store.get_template(saved)["updated_at"]
    time.sleep(1.1)
    assert store.update_template(saved, "Mới", {"campaign_name": "B"})
    assert store.get_template(saved)["updated_at"] != before
    page = client.get("/templates").get_data(as_text=True)
    assert store.get_template(saved)["updated_at"] in page
    spec = _spec("{account_name} {date}")
    job_id = store.create_job("{account_name} {date}", spec, [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=True)
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    body = client.get(f"/jobs/{job_id}").get_data(as_text=True)
    assert "{account_name}" not in body
    assert "Thời trang" in body
    data = client.get(f"/api/jobs/{job_id}").get_json()
    assert data["items"][0]["status"] == "ok"
    assert "{account_name}" not in data["items"][0]["error_vi"]
    assert "Thời trang" in data["items"][0]["error_vi"]


def test_real_run_badge_says_created(client, app):
    store = app.extensions["adflow"]["store"]
    job_id = store.create_job("R22BADGE", _spec("R22BADGE"), [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version="r22-badge")
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    data = client.get(f"/api/jobs/{job_id}").get_json()
    assert data["items"][0]["status"] == "done"


def test_progressive_jpeg_and_polyglot_and_box_cap():
    from app import _magic_ok

    def segment(marker, payload):
        return bytes([0xFF, marker]) + (2 + len(payload)).to_bytes(2, "big") + payload

    progressive = b"\xff\xd8" + segment(0xC4, b"dht") + segment(0xDA, b"\x00") + b"scan-one" + segment(0xC4, b"dht2") + segment(0xDA, b"\x01") + b"scan-two" + b"\xff\xd9"
    assert _magic_ok("prog.jpg", progressive)
    free = _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + _box(b"free", b"<embed src=x>") + _box(b"mdat", b"\x00" * 8)
    assert not _magic_ok("embed.mp4", free)
    assert not _magic_ok("focus.mp4", _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + _box(b"free", b"onfocus=alert(1)") + _box(b"mdat", b"ok"))
    assert not _magic_ok("nul.mp4", _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + _box(b"free", b"<scr\x00ipt>") + _box(b"mdat", b"ok"))
    assert not _magic_ok("ent.mp4", _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + _box(b"free", b"&#106;avascript:alert(1)") + _box(b"mdat", b"ok"))
    assert not _magic_ok("u32.mp4", _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + _box(b"free", "<script>".encode("utf-32le")) + _box(b"mdat", b"ok"))
    assert _magic_ok("img.mp4", _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + _box(b"mdat", b"<img onerror=1>"))
    boxes = _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + _box(b"mdat", b"\x00")
    boxes += _box(b"free", b"") * 10001
    assert not _magic_ok("dos.mp4", boxes)


def test_video_info_requires_video_ids(app):
    store = app.extensions["adflow"]["store"]
    api = _api(app, store)
    assert api.video_info(A, "v")["list"][0]["video_id"] == "v"
    import urllib.request

    url = app.extensions["adflow"]["config"].api_base + f"/file/video/ad/info/?advertiser_id={A}&video_id=v"
    with urllib.request.urlopen(urllib.request.Request(url, headers={"Access-Token": store.read_token()})) as response:
        body = response.read()
    assert b"video_ids" in body
