"""QA R20: huỷ khi create đang bay không được tạo trùng, và video thô phải bind từng TK."""

import io
import json
import threading
import time
from pathlib import Path

import builder
from security import hash_password
from tests.test_qa_r18 import MP4, _csrf, _spec
from tiktok_api import TikTokAPI, TikTokError

A = "7200000000000002001"
B = "7200000000000002002"


def _api(app, store):
    return TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())


def _camps(app, store, advertiser, name):
    rows = _api(app, store).campaign_get(advertiser).get("list") or []
    return [row for row in rows if name in str(row.get("campaign_name") or "")]


def _groups(app, store, advertiser, campaign_id):
    rows = _api(app, store).adgroup_get(advertiser).get("list") or []
    return [row for row in rows if row.get("campaign_id") == campaign_id]


def _ads(app, store, advertiser, adgroup_id):
    rows = _api(app, store).ad_get(advertiser).get("list") or []
    return [row for row in rows if row.get("adgroup_id") == adgroup_id]


def _wait(store, job_id):
    deadline = time.time() + 8
    while time.time() < deadline:
        job = store.get_job(job_id)
        if job and job["status"] in ("success", "failed", "partial", "stopped", "cancelled"):
            return job
        time.sleep(0.05)
    return store.get_job(job_id)


def _dry_then_real(client, store, token, name):
    store.save_wizard_draft(name, _spec(name), name, "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = name
        sess["csrf"] = token
    dry = client.post("/bulk", data={"csrf": token, "enabled": A, "dry_run": "1"}, follow_redirects=False)
    dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, dry_id)["status"] == "success"
    real = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    real_id = int(real.headers["Location"].rstrip("/").split("/")[-1])
    return dry_id, real_id


def test_cancel_during_inflight_create_reconciles_instead_of_duplicating(client, app, monkeypatch):
    monkeypatch.setenv("ADFLOW_INFLIGHT_GRACE", "0.8")
    monkeypatch.setenv("ADFLOW_MOCK_DEDUPE", "0")
    store = app.extensions["adflow"]["store"]
    token = _csrf(client)
    started = threading.Event()
    original = TikTokAPI.campaign_create

    def slow(self, body):
        if "R20DUP" in str(body.get("campaign_name") or ""):
            started.set()
            time.sleep(0.35)
        return original(self, body)

    monkeypatch.setattr(TikTokAPI, "campaign_create", slow)
    dry_id, real_id = _dry_then_real(client, store, token, "R20DUP")
    assert started.wait(3)
    client.post(f"/jobs/{real_id}/cancel", data={"csrf": token, "guard_confirm": "1"})
    version = store.get_setting(f"job_version:{real_id}")
    assert store.get_launch_claim(version, A)["status"] == "unknown"
    follow = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    follow_id = int(follow.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, real_id)["status"] == "cancelled"
    follow_job = _wait(store, follow_id)
    camps = _camps(app, store, A, "R20DUP")
    assert follow_job["status"] == "success", follow_job["items"][0].get("error")
    assert len(camps) == 1
    assert camps[0]["operation_status"] == "ENABLE"


def test_cancel_during_inflight_adgroup_does_not_duplicate(client, app, monkeypatch):
    monkeypatch.setenv("ADFLOW_INFLIGHT_GRACE", "0.8")
    monkeypatch.setenv("ADFLOW_MOCK_DEDUPE", "0")
    store = app.extensions["adflow"]["store"]
    token = _csrf(client)
    started = threading.Event()
    original = TikTokAPI.adgroup_create

    def slow(self, body):
        if str(body.get("adgroup_name") or "").startswith("Nhom"):
            started.set()
            time.sleep(0.35)
        return original(self, body)

    monkeypatch.setattr(TikTokAPI, "adgroup_create", slow)
    dry_id, real_id = _dry_then_real(client, store, token, "R20ADG")
    assert started.wait(3)
    client.post(f"/jobs/{real_id}/cancel", data={"csrf": token, "guard_confirm": "1"})
    version = store.get_setting(f"job_version:{real_id}")
    assert store.get_launch_claim(version, A)["status"] == "unknown"
    follow = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    follow_id = int(follow.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, real_id)["status"] == "cancelled"
    follow_job = _wait(store, follow_id)
    camps = _camps(app, store, A, "R20ADG")
    assert follow_job["status"] == "success", follow_job["items"][0].get("error")
    assert len(camps) == 1
    groups = _groups(app, store, A, camps[0]["campaign_id"])
    assert len(groups) == 1
    assert camps[0]["operation_status"] == "ENABLE"
    assert groups[0]["operation_status"] == "ENABLE"


def test_raw_video_id_is_bound_before_any_campaign(app):
    store = app.extensions["adflow"]["store"]
    path = Path(app.extensions["adflow"]["config"].data_dir) / "uploads" / "raw.mp4"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(MP4)
    from tiktok_api import file_upload_id

    source = file_upload_id(_api(app, store).upload_video(A, str(path)), "video_id")
    spec = _spec("R20RAW")
    spec["ad"]["video_id"] = source
    spec["ad"]["media_id"] = ""
    job_id = store.create_job(
        "R20RAW",
        spec,
        [{"advertiser_id": A, "overrides": {"_item_index": 0}}, {"advertiser_id": B, "overrides": {"_item_index": 1}}],
        dry_run=False,
        launch_version="r20-raw",
    )
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    job = store.get_job(job_id)
    assert job["status"] == "success", [item.get("error") for item in job["items"]]
    assert len(_camps(app, store, A, "R20RAW")) == 1
    assert len(_camps(app, store, B, "R20RAW")) == 1
    groups_b = _api(app, store).adgroup_get(B).get("list") or []
    ads_b = _api(app, store).ad_get(B).get("list") or []
    assert len(groups_b) >= 1 and len(ads_b) >= 1


def test_reused_disabled_parents_are_enabled_again(app):
    store = app.extensions["adflow"]["store"]
    spec = _spec("R20ENABLE")
    spec["ad"]["operation_status"] = "ENABLE"
    job_id = store.create_job(
        "R20ENABLE",
        spec,
        [{"advertiser_id": A, "overrides": {"_item_index": 0}}],
        dry_run=False,
        launch_version="r20-enable",
    )
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    assert store.get_job(job_id)["status"] == "success"
    version = "r20-enable"
    claim = store.get_launch_claim(version, A)
    api = _api(app, store)
    api.campaign_status_update(A, [claim["campaign_id"]], "DISABLE")
    api.adgroup_status_update(A, [claim["adgroup_id"]], "DISABLE")
    import mock_tiktok

    with mock_tiktok._lock:
        mock_tiktok.STATE["ads"] = [row for row in mock_tiktok.STATE["ads"] if row.get("adgroup_id") != claim["adgroup_id"]]
    store._write(
        "UPDATE launch_claims SET status = 'partial', ad_id = '' WHERE version_id = ? AND advertiser_id = ?",
        (version, A),
    )
    kept = json.dumps({"created": {"campaign_id": claim["campaign_id"], "adgroup_id": claim["adgroup_id"], "ad_ids": []}})
    store._write(
        "UPDATE job_items SET status = 'pending', error = NULL, result_json = ? WHERE job_id = ?",
        (kept, job_id),
    )
    store.update_job_status(job_id, "failed")
    app.extensions["adflow"]["jobs"].resume_stuck(job_id, confirmed=True)
    done = _wait(store, job_id)
    assert done["status"] == "success", done["items"][0].get("error")
    camp = _camps(app, store, A, "R20ENABLE")[0]
    group = _groups(app, store, A, camp["campaign_id"])[0]
    ad = _ads(app, store, A, group["adgroup_id"])[0]
    assert camp["operation_status"] == "ENABLE"
    assert group["operation_status"] == "ENABLE"
    assert ad["operation_status"] == "ENABLE"


def test_stopall_and_pause_use_the_smart_plus_endpoint(app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    calls = []
    original = TikTokAPI.smart_plus_campaign_status_update
    plain = TikTokAPI.campaign_status_update

    def smart(self, advertiser_id, ids, status):
        calls.append(("smart", list(ids), status))
        return original(self, advertiser_id, ids, status)

    def regular(self, advertiser_id, ids, status):
        calls.append(("plain", list(ids), status))
        return plain(self, advertiser_id, ids, status)

    monkeypatch.setattr(TikTokAPI, "smart_plus_campaign_status_update", smart)
    monkeypatch.setattr(TikTokAPI, "campaign_status_update", regular)
    spec = builder.template_to_spec(
        builder.form_to_template(
            {
                "mode": "smart_plus",
                "objective": "LEAD_GENERATION",
                "campaign_name": "R20SMARTSTOP",
                "video_id": "v",
                "ad_texts": "Noi dung",
                "landing_url": "https://example.com",
                "lead_destination": "INSTANT_FORM",
                "budget_VND": "300000",
            }
        )
    )
    job_id = store.create_job(
        "R20SMARTSTOP",
        spec,
        [{"advertiser_id": A, "overrides": {"_item_index": 0}}],
        dry_run=False,
        launch_version="r20-smart-stop",
    )
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    assert store.get_job(job_id)["status"] == "success", store.get_job(job_id)["items"][0].get("error")
    from app import _pause_campaigns, _execute

    api = _api(app, store)
    calls.clear()
    _pause_campaigns(api, A)
    assert any(kind == "smart" and status == "DISABLE" for kind, _ids, status in calls)
    calls.clear()
    assert _execute(api, A, {"action": "pause_campaign"}, 0) == ""
    assert any(kind == "smart" for kind, _ids, _status in calls)


def test_failed_template_upload_removes_the_file(client, app, monkeypatch):
    store = app.extensions["adflow"]["store"]

    def boom(self, advertiser_id, file_path):
        raise TikTokError("upload down", code=40002)

    monkeypatch.setattr(TikTokAPI, "upload_video", boom)
    token = _csrf(client, "/wizard")
    page = client.get("/wizard").get_data(as_text=True)
    from tests.test_qa_r18 import _wizard_form

    form = _wizard_form(page)
    fields = []
    for key, value in form["fields"]:
        if key == "name" and not value:
            value = "Upload loi"
        if key == "pixel_id" and not value:
            value = next((opt["value"] for opt in form["selects"].get("pixel_id", []) if opt["value"]), value)
        fields.append((key, value))
    fields.append(("action", "save"))
    payload = {}
    for key, value in fields:
        payload.setdefault(key, []).append(value)
    data = {key: value[0] if len(value) == 1 else value for key, value in payload.items()}
    data["csrf"] = token
    data["new_videos"] = (io.BytesIO(MP4), "loi.mp4")
    response = client.post("/wizard", data=data)
    assert response.status_code == 200
    assert store.list_media() == []
    uploads = Path(app.extensions["adflow"]["config"].data_dir) / "uploads"
    assert not uploads.exists() or not any(uploads.iterdir())


def test_polyglot_signatures_are_rejected_on_every_upload(client, app):
    store = app.extensions["adflow"]["store"]
    token = _csrf(client, "/wizard")
    samples = [
        ("late.mp4", b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 70000 + b"<html>"),
        ("body.mp4", b"\x00\x00\x00\x18ftypmp42" + b"<body onload=alert(1)>"),
        ("img.mp4", b"\x00\x00\x00\x18ftypmp42" + b"<img onerror=alert(1)>"),
        ("photo.jpg", b"\xff\xd8\xff" + b"<html><script>alert(1)</script>"),
    ]
    for name, blob in samples:
        response = client.post(
            "/creatives/upload",
            data={"csrf": token, "file": (io.BytesIO(blob), name)},
            follow_redirects=True,
        )
        assert response.status_code == 200
        text = response.get_data(as_text=True)
        assert "không khớp" in text or "nội dung lạ" in text
    assert store.list_media() == []
    page = client.get("/wizard")
    assert page.headers["X-Content-Type-Options"] == "nosniff"


def test_media_delete_is_admin_only_and_does_not_follow_external_referers(client, app):
    store = app.extensions["adflow"]["store"]
    token = _csrf(client)
    uploaded = client.post(
        "/creatives/upload",
        data={"csrf": token, "file": (io.BytesIO(MP4), "keep.mp4")},
        follow_redirects=False,
    )
    assert uploaded.status_code == 302
    media_id = store.list_media()[0]["id"]
    leaked = client.post(
        f"/media/{media_id}/delete",
        data={"csrf": token, "guard_confirm": "1"},
        headers={"Referer": "https://evil.example/phish"},
        follow_redirects=False,
    )
    assert leaked.status_code == 302
    assert "evil.example" not in leaked.headers["Location"]
    assert store.get_media(media_id) is None

    again = client.post(
        "/creatives/upload",
        data={"csrf": token, "file": (io.BytesIO(MP4), "staff.mp4")},
        follow_redirects=False,
    )
    assert again.status_code == 302
    media_id = store.list_media()[0]["id"]
    staff = app.test_client()
    store.upsert_user("staff20@x.vn", hash_password("Staff@123"), "staff")
    staff_token = _csrf(staff, "/login")
    staff.post("/login", data={"csrf": staff_token, "email": "staff20@x.vn", "password": "Staff@123"})
    staff_token = _csrf(staff, "/wizard")
    denied = staff.post(f"/media/{media_id}/delete", data={"csrf": staff_token})
    assert denied.status_code == 403
    assert store.get_media(media_id) is not None
    page = client.get("/wizard").get_data(as_text=True)
    assert "Xoá video này khỏi thư viện?" in page


def test_posting_a_missing_template_is_404(client, app):
    store = app.extensions["adflow"]["store"]
    before = len(store.list_templates())
    token = _csrf(client, "/wizard")
    response = client.post("/templates/99999", data={"csrf": token, "name": "Ma", "action": "save", "objective": "GMV_MAX"})
    assert response.status_code == 404
    assert len(store.list_templates()) == before
