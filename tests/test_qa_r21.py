"""QA R21: worker còn sống sau grace, Smart+ theo API thật, và file media đúng cấu trúc."""

import io
import threading
import time
from pathlib import Path

import builder
from security import hash_password
from tests.test_qa_r18 import MP4, _box, _csrf, _spec
from tiktok_api import TikTokAPI, TikTokError

A = "7200000000000002001"
B = "7200000000000002002"


def _api(app, store):
    return TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())


def _wait(store, job_id, seconds=20):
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
    dry = client.post("/bulk", data={"csrf": token, "enabled": A, "dry_run": "1"}, follow_redirects=False)
    dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, dry_id)["status"] == "success"
    real = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    real_id = int(real.headers["Location"].rstrip("/").split("/")[-1])
    return dry_id, real_id


def _patch_create(monkeypatch, kind, marker, started, delay):
    method = {"campaign": "campaign_create", "adgroup": "adgroup_create", "ad": "ad_create"}[kind]
    field = {"campaign": "campaign_name", "adgroup": "adgroup_name", "ad": "ad_name"}[kind]
    original = getattr(TikTokAPI, method)

    def slow(self, body):
        if marker in str(body.get(field) or ""):
            started.set()
            time.sleep(delay)
        return original(self, body)

    monkeypatch.setattr(TikTokAPI, method, slow)


def test_cancel_longer_than_grace_does_not_duplicate_or_disable_the_new_run(client, app, monkeypatch):
    """slowbefore dài hơn grace: dedupe tắt không tạo trùng, dedupe bật không để worker cũ tắt object của job mới."""
    monkeypatch.setenv("ADFLOW_INFLIGHT_GRACE", "0.4")
    monkeypatch.setenv("ADFLOW_MOCK_DEDUPE", "0")
    store = app.extensions["adflow"]["store"]
    token = _csrf(client)
    started = threading.Event()
    _patch_create(monkeypatch, "campaign", "R21LONG", started, 1.2)
    dry_id, real_id = _launch(client, store, token, "R21LONG")
    assert started.wait(3)
    client.post(f"/jobs/{real_id}/cancel", data={"csrf": token, "guard_confirm": "1"})
    version = store.get_setting(f"job_version:{real_id}")
    assert store.get_launch_claim(version, A)["status"] == "unknown"
    follow = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    follow_id = int(follow.headers["Location"].rstrip("/").split("/")[-1])
    follow_job = _wait(store, follow_id)
    assert follow_job["status"] == "success", follow_job["items"][0].get("error")
    camps = _rows(_api(app, store), "campaign", A, "R21LONG")
    assert len(camps) == 1
    assert camps[0]["operation_status"] == "ENABLE"
    groups = _api(app, store).adgroup_get(A).get("list") or []
    ads = _api(app, store).ad_get(A).get("list") or []
    assert len([row for row in groups if row.get("campaign_id") == camps[0]["campaign_id"]]) == 1
    group_id = next(row["adgroup_id"] for row in groups if row.get("campaign_id") == camps[0]["campaign_id"])
    assert len([row for row in ads if row.get("adgroup_id") == group_id]) == 1
    assert all(row["operation_status"] == "ENABLE" for row in groups if row.get("campaign_id") == camps[0]["campaign_id"])


def test_dedupe_on_old_worker_does_not_disable_after_the_new_job(client, app, monkeypatch):
    monkeypatch.setenv("ADFLOW_INFLIGHT_GRACE", "0.4")
    monkeypatch.setenv("ADFLOW_MOCK_DEDUPE", "1")
    store = app.extensions["adflow"]["store"]
    token = _csrf(client)
    started = threading.Event()
    _patch_create(monkeypatch, "adgroup", "Nhom", started, 1.2)
    dry_id, real_id = _launch(client, store, token, "R21DEDUP")
    assert started.wait(3)
    client.post(f"/jobs/{real_id}/cancel", data={"csrf": token, "guard_confirm": "1"})
    follow = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    follow_id = int(follow.headers["Location"].rstrip("/").split("/")[-1])
    follow_job = _wait(store, follow_id)
    assert follow_job["status"] == "success", follow_job["items"][0].get("error")
    api = _api(app, store)
    camps = _rows(api, "campaign", A, "R21DEDUP")
    assert len(camps) == 1 and camps[0]["operation_status"] == "ENABLE"
    groups = [row for row in (api.adgroup_get(A).get("list") or []) if row.get("campaign_id") == camps[0]["campaign_id"]]
    assert len(groups) == 1 and groups[0]["operation_status"] == "ENABLE"


def test_lost_owner_does_not_disable_or_overwrite_the_claim(client, app, monkeypatch):
    monkeypatch.setenv("ADFLOW_INFLIGHT_GRACE", "0.2")
    store = app.extensions["adflow"]["store"]
    token = _csrf(client)
    started = threading.Event()
    _patch_create(monkeypatch, "campaign", "R21OWN", started, 0.6)
    _dry, real_id = _launch(client, store, token, "R21OWN")
    assert started.wait(3)
    client.post(f"/jobs/{real_id}/cancel", data={"csrf": token, "guard_confirm": "1"})
    version = store.get_setting(f"job_version:{real_id}")
    store._write("UPDATE launch_claims SET job_id = 999999 WHERE version_id = ? AND advertiser_id = ?", (version, A))
    assert _wait(store, real_id)["status"] == "cancelled"
    camp = None
    deadline = time.time() + 5
    while time.time() < deadline:
        camps = _rows(_api(app, store), "campaign", A, "R21OWN")
        disabled = camps and camps[0].get("operation_status") == "DISABLE"
        audited = any(row["action"] == "orphan_disabled" for row in store.recent_audit(30))
        if disabled and audited:
            camp = camps[0]
            break
        time.sleep(0.05)
    assert camp is not None and camp["operation_status"] == "DISABLE"
    assert any(row["action"] == "orphan_disabled" for row in store.recent_audit(30))
    assert store.get_launch_claim(version, A)["job_id"] == 999999


def test_cancel_during_ad_create_reenables_the_ad(client, app, monkeypatch):
    monkeypatch.setenv("ADFLOW_INFLIGHT_GRACE", "2")
    store = app.extensions["adflow"]["store"]
    token = _csrf(client)
    started = threading.Event()
    _patch_create(monkeypatch, "ad", "R21AD", started, 0.45)
    spec = _spec("R21AD")
    spec["ad"]["operation_status"] = "ENABLE"
    store.save_wizard_draft("R21AD", spec, "R21AD", "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = "R21AD"
        sess["csrf"] = token
    dry = client.post("/bulk", data={"csrf": token, "enabled": A, "dry_run": "1"}, follow_redirects=False)
    dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, dry_id)["status"] == "success"
    real = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    real_id = int(real.headers["Location"].rstrip("/").split("/")[-1])
    assert started.wait(3)
    client.post(f"/jobs/{real_id}/cancel", data={"csrf": token, "guard_confirm": "1"})
    follow = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    follow_id = int(follow.headers["Location"].rstrip("/").split("/")[-1])
    follow_job = _wait(store, follow_id)
    assert follow_job["status"] == "success", follow_job["items"][0].get("error")
    api = _api(app, store)
    camp = _rows(api, "campaign", A, "R21AD")[0]
    group = next(row for row in api.adgroup_get(A).get("list") or [] if row.get("campaign_id") == camp["campaign_id"])
    ad = next(row for row in api.ad_get(A).get("list") or [] if row.get("adgroup_id") == group["adgroup_id"])
    assert camp["operation_status"] == "ENABLE"
    assert group["operation_status"] == "ENABLE"
    assert ad["operation_status"] == "ENABLE"
    assert len([row for row in api.ad_get(A).get("list") or [] if row.get("adgroup_id") == group["adgroup_id"]]) == 1


def test_pause_uses_automation_type_and_keeps_going_after_one_batch_fails(app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    api = _api(app, store)
    plain = api.campaign_create({"advertiser_id": A, "campaign_name": "R21PLAIN", "objective_type": "TRAFFIC", "operation_status": "ENABLE"})
    smart = api.smart_plus_campaign_create({"advertiser_id": A, "campaign_name": "R21SMART", "objective_type": "LEAD_GENERATION", "operation_status": "ENABLE"})
    original_get = TikTokAPI.campaign_get
    original_plain = TikTokAPI.campaign_status_update
    original_smart = TikTokAPI.smart_plus_campaign_status_update
    calls = []

    def realistic(self, advertiser_id):
        data = original_get(self, advertiser_id)
        for row in data.get("list") or []:
            row.pop("smart_plus", None)
        return data

    def plain_update(self, advertiser_id, ids, status):
        calls.append(("plain", list(ids)))
        return original_plain(self, advertiser_id, ids, status)

    def smart_update(self, advertiser_id, ids, status):
        calls.append(("smart", list(ids)))
        raise TikTokError("smart batch down", code=40002)

    monkeypatch.setattr(TikTokAPI, "campaign_get", realistic)
    monkeypatch.setattr(TikTokAPI, "campaign_status_update", plain_update)
    monkeypatch.setattr(TikTokAPI, "smart_plus_campaign_status_update", smart_update)
    from app import _pause_campaigns

    errors = _pause_campaigns(api, A)
    assert errors and "smart batch down" in errors[0]
    assert ("plain", [plain["campaign_id"]]) in [(kind, ids) for kind, ids in calls]
    assert any(kind == "smart" and smart["campaign_id"] in ids for kind, ids in calls)
    assert _rows(api, "campaign", A, "R21PLAIN")[0]["operation_status"] == "DISABLE"
    assert _rows(api, "campaign", A, "R21SMART")[0]["operation_status"] == "ENABLE"


def test_unknown_raw_video_fails_before_create_including_dry_run(app):
    store = app.extensions["adflow"]["store"]
    spec = _spec("R21GHOST")
    spec["ad"]["video_id"] = "nowhere-video"
    spec["ad"]["media_id"] = ""
    dry = store.create_job("R21GHOST", spec, [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=True, launch_version="")
    app.extensions["adflow"]["jobs"].run_inline(dry, confirmed=True)
    dry_job = store.get_job(dry)
    assert dry_job["status"] == "failed"
    assert "Không gắn được video" in (dry_job["items"][0].get("error") or "")
    real = store.create_job(
        "R21GHOST",
        spec,
        [{"advertiser_id": A, "overrides": {"_item_index": 0}}, {"advertiser_id": B, "overrides": {"_item_index": 1}}],
        dry_run=False,
        launch_version="r21-ghost",
    )
    app.extensions["adflow"]["jobs"].run_inline(real, confirmed=True)
    job = store.get_job(real)
    assert job["status"] == "failed"
    assert _rows(_api(app, store), "campaign", A, "R21GHOST") == []
    assert _rows(_api(app, store), "campaign", B, "R21GHOST") == []


def test_media_structure_ignores_mdat_and_rejects_polyglots(client, app):
    from app import _magic_ok

    mdat = _box(b"mdat", b"\x00" * 64 + b"<img onerror=alert(1)>" + b"\x00" * 128)
    clean = _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + mdat
    assert _magic_ok("clip.mp4", clean)
    free = _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + _box(b"free", b"<object data=x>") + _box(b"mdat", b"\x00" * 8)
    assert not _magic_ok("object.mp4", free)
    assert not _magic_ok("trail.mp4", clean + b"<math><a xlink:href=javascript:alert(1)>")
    assert not _magic_ok("style.mp4", _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + _box(b"free", b"<style>@import 'javascript:x'") + _box(b"mdat", b"ok"))
    assert not _magic_ok("meta.mp4", _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + _box(b"free", b"<meta http-equiv=refresh>") + _box(b"moov", b"m"))
    assert not _magic_ok("click.mp4", _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + _box(b"free", b"onclick=alert(1)") + _box(b"mdat", b"ok"))
    assert not _magic_ok("over.mp4", _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + _box(b"free", b"onmouseover=alert(1)") + _box(b"mdat", b"ok"))
    assert not _magic_ok("utf.mp4", _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + _box(b"free", "<script>".encode("utf-16le")) + _box(b"mdat", b"ok"))
    jpeg = b"\xff\xd8\xff\xda\x00\x02" + b"<img onerror=1>" + b"\xff\xd9"
    assert _magic_ok("photo.jpg", jpeg)
    assert not _magic_ok("bad.jpg", jpeg + b"<script>alert(1)</script>")
    assert not _magic_ok("head.jpg", b"\xff\xd8\xff\xfe\x00\x10<script>alert(1)></x>\xff\xd9")
    token = _csrf(client, "/wizard")
    rejected = client.post(
        "/creatives/upload",
        data={"csrf": token, "file": (io.BytesIO(clean + b"<object data=1>"), "tail.mp4")},
        follow_redirects=True,
    )
    assert "không khớp" in rejected.get_data(as_text=True)
    accepted = client.post(
        "/creatives/upload",
        data={"csrf": token, "file": (io.BytesIO(clean), "clean.mp4")},
        follow_redirects=False,
    )
    assert accepted.status_code == 302


def test_template_zero_and_missing_get_are_404(client, app):
    store = app.extensions["adflow"]["store"]
    before = len(store.list_templates())
    token = _csrf(client, "/wizard")
    for path in ("/templates/0", "/templates/00", "/templates/999999"):
        posted = client.post(path, data={"csrf": token, "name": "Ma", "action": "save", "objective": "TRAFFIC"})
        assert posted.status_code == 404
        fetched = client.get(path)
        assert fetched.status_code == 404
    assert len(store.list_templates()) == before


def test_admin_can_reenable_a_cancelled_launch_and_failure_is_audited(client, app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    spec = _spec("R21ON")
    spec["ad"]["operation_status"] = "ENABLE"
    job_id = store.create_job("R21ON", spec, [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version="r21-on")
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    assert store.get_job(job_id)["status"] == "success"
    claim = store.get_launch_claim("r21-on", A)
    api = _api(app, store)
    api.campaign_status_update(A, [claim["campaign_id"]], "DISABLE")
    api.adgroup_status_update(A, [claim["adgroup_id"]], "DISABLE")
    api.ad_status_update(A, [claim["ad_id"]], "DISABLE")
    store.update_job_status(job_id, "cancelled")
    token = _csrf(client)
    page = client.get(f"/jobs/{job_id}").get_data(as_text=True)
    assert "Bật lại" in page
    saved = client.post(f"/jobs/{job_id}/reenable", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert saved.status_code == 200
    assert _rows(api, "campaign", A, "R21ON")[0]["operation_status"] == "ENABLE"
    group = next(row for row in api.adgroup_get(A).get("list") or [] if row.get("adgroup_id") == claim["adgroup_id"])
    ad = next(row for row in api.ad_get(A).get("list") or [] if row.get("ad_id") == claim["ad_id"])
    assert group["operation_status"] == "ENABLE"
    assert ad["operation_status"] == "ENABLE"
    assert any(row["action"] == "reenable" for row in store.recent_audit(20))
    api.campaign_status_update(A, [claim["campaign_id"]], "DISABLE")

    def fail(self, advertiser_id, ids, status):
        raise TikTokError("status down", code=40002)

    monkeypatch.setattr(TikTokAPI, "campaign_status_update", fail)
    again = client.post(f"/jobs/{job_id}/reenable", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert again.status_code == 200
    assert any(row["action"] == "reenable_failed" for row in store.recent_audit(20))


def test_media_delete_hides_the_button_matches_email_and_keeps_the_query(client, app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    token = _csrf(client)
    uploaded = client.post(
        "/creatives/upload",
        data={"csrf": token, "file": (io.BytesIO(MP4), "owned.mp4")},
        follow_redirects=False,
    )
    assert uploaded.status_code == 302
    media_id = store.list_media()[0]["id"]
    store._write("UPDATE media SET owner_email = ? WHERE id = ?", ("Staff21@X.vn", media_id))
    staff = app.test_client()
    store.upsert_user("staff21@x.vn", hash_password("Staff@123"), "staff")
    staff_token = _csrf(staff, "/login")
    staff.post("/login", data={"csrf": staff_token, "email": "staff21@x.vn", "password": "Staff@123"})
    staff_token = _csrf(staff, "/wizard")
    page = staff.get("/wizard").get_data(as_text=True)
    assert f"/media/{media_id}/delete" in page
    other = store.add_media("admin-only.mp4", 4, "/tmp/nope.mp4", "vid", "video", "admin@adflow.local")
    hidden = staff.get("/wizard").get_data(as_text=True)
    assert f"/media/{other}/delete" not in hidden
    gone = staff.post(
        f"/media/{media_id}/delete",
        data={"csrf": staff_token},
        headers={"Referer": "http://localhost/templates?x=1"},
        follow_redirects=False,
    )
    assert gone.status_code == 302
    assert gone.headers["Location"].endswith("/templates?x=1")
    assert store.get_media(media_id) is None

    def boom(self, advertiser_id, file_path):
        raise RuntimeError("disk")

    monkeypatch.setattr(TikTokAPI, "upload_video", boom)
    uploads = Path(app.extensions["adflow"]["config"].data_dir) / "uploads"
    before = {path.name for path in uploads.iterdir()} if uploads.exists() else set()
    try:
        client.post("/creatives/upload", data={"csrf": token, "file": (io.BytesIO(MP4), "boom.mp4")})
    except RuntimeError:
        pass
    after = {path.name for path in uploads.iterdir()} if uploads.exists() else set()
    assert after == before
