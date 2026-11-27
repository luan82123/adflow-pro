"""QA R19: video theo từng tài khoản, huỷ không để object ENABLE, và lưu mẫu tại chỗ."""

import io
import time
from pathlib import Path

import builder
from tests.test_qa_r18 import MP4, _csrf, _spec, _wizard_form
from tiktok_api import TikTokAPI, TikTokError

A = "7200000000000002001"
B = "7200000000000002002"


def _api(app, store):
    return TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())


def _video_of(row):
    if row.get("video_id"):
        return str(row["video_id"])
    creatives = row.get("creatives") or []
    if creatives and creatives[0].get("video_id"):
        return str(creatives[0]["video_id"])
    for item in row.get("creative_list") or []:
        video = ((item.get("creative_info") or {}).get("video_info") or {}).get("video_id")
        if video:
            return str(video)
    return ""


def _ads(app, store, advertiser, name):
    rows = _api(app, store).ad_get(advertiser).get("list") or []
    return [row for row in rows if str(row.get("ad_name") or "").startswith(name)]


def _campaigns(app, store, advertiser, name):
    rows = _api(app, store).campaign_get(advertiser).get("list") or []
    return [row for row in rows if str(row.get("campaign_name") or "").startswith(name)]


def _wait(store, job_id, want=""):
    deadline = time.time() + 8
    while time.time() < deadline:
        job = store.get_job(job_id)
        if want and job and job["status"] == want:
            return job
        if not want and job and job["status"] in ("success", "failed", "partial", "stopped", "cancelled"):
            return job
        time.sleep(0.05)
    return store.get_job(job_id)


def test_each_account_gets_its_own_video_before_any_campaign(client, app, tmp_path):
    store = app.extensions["adflow"]["store"]
    path = Path(app.extensions["adflow"]["config"].data_dir) / "uploads" / "clip.mp4"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(MP4)
    from tiktok_api import file_upload_id

    first = file_upload_id(_api(app, store).upload_video(A, str(path)), "video_id")
    media_id = store.add_media("clip.mp4", len(MP4), str(path), first, "video")
    store.save_media_video(media_id, A, first)
    spec = _spec("R19MULTI")
    spec["ad"]["media_id"] = str(media_id)
    spec["ad"]["video_id"] = first
    job_id = store.create_job(
        "R19MULTI",
        spec,
        [{"advertiser_id": A, "overrides": {"_item_index": 0}}, {"advertiser_id": B, "overrides": {"_item_index": 1}}],
        dry_run=False,
        launch_version="r19-multi",
    )
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    job = store.get_job(job_id)
    assert job["status"] == "success", [item.get("error") for item in job["items"]]
    ads_a = _ads(app, store, A, "R19MULTI")
    ads_b = _ads(app, store, B, "R19MULTI")
    assert len(ads_a) == 1 and len(ads_b) == 1
    assert _video_of(ads_a[0]) == first
    assert _video_of(ads_b[0]) not in ("", first)
    assert _campaigns(app, store, B, "R19MULTI")
    assert store.get_media_video(media_id, B) == _video_of(ads_b[0])

    before = len(_campaigns(app, store, B, "R19LIB"))
    spec["campaign"]["campaign_name"] = "R19LIB"
    spec["adgroup"]["adgroup_name"] = "R19LIB"
    spec["ad"]["ad_name"] = "R19LIB"
    again = store.create_job(
        "R19LIB",
        spec,
        [{"advertiser_id": B, "overrides": {"_item_index": 0}}],
        dry_run=False,
        launch_version="r19-lib",
    )
    app.extensions["adflow"]["jobs"].run_inline(again, confirmed=True)
    assert store.get_job(again)["status"] == "success"
    assert store.get_media_video(media_id, B) == _video_of(_ads(app, store, B, "R19LIB")[0])
    assert len(_campaigns(app, store, B, "R19LIB")) == before + 1


def test_failed_video_bind_does_not_create_a_campaign(app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    path = Path(app.extensions["adflow"]["config"].data_dir) / "uploads" / "bad.mp4"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(MP4)
    media_id = store.add_media("bad.mp4", len(MP4), str(path), "", "video")

    def boom(self, advertiser_id, file_path):
        raise TikTokError("upload down", code=40002)

    monkeypatch.setattr(TikTokAPI, "upload_video", boom)
    spec = _spec("R19NOCAMP")
    spec["ad"]["media_id"] = str(media_id)
    spec["ad"]["video_id"] = "missing"
    before = len(_campaigns(app, store, A, "R19NOCAMP"))
    result = app.extensions["adflow"]["jobs"].runner.call(
        {"advertiser_id": A, "overrides": {"_item_index": 0}},
        spec,
        dry_run=False,
    )
    assert result["ok"] is False
    assert "Không tải được video" in result["errors"][0]
    assert len(_campaigns(app, store, A, "R19NOCAMP")) == before


def test_disable_retries_and_warns_and_smart_uses_its_endpoint(app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    calls = {"smart": 0, "plain": 0}
    original_plain = TikTokAPI.campaign_status_update

    def plain(self, advertiser_id, ids, status):
        calls["plain"] += 1
        raise TikTokError("status down", code=40002)

    def smart(self, advertiser_id, ids, status):
        calls["smart"] += 1
        return original_plain(self, advertiser_id, ids, status)

    monkeypatch.setattr(TikTokAPI, "campaign_status_update", plain)
    monkeypatch.setattr(TikTokAPI, "smart_plus_campaign_status_update", smart)
    original_create = TikTokAPI.campaign_create

    def create(self, body):
        store.set_setting("launch_halt", "1")
        return original_create(self, body)

    monkeypatch.setattr(TikTokAPI, "campaign_create", create)
    spec = _spec("R19STOP")
    job_id = store.create_job("R19STOP", spec, [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version="r19-stop")
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    job = store.get_job(job_id)
    assert job["status"] in ("stopped", "cancelled")
    assert "Không tắt được campaign" in (job["items"][0]["error"] or "")
    assert calls["plain"] >= 2
    assert _campaigns(app, store, A, "R19STOP")[0]["operation_status"] == "ENABLE"
    assert store._all("SELECT action FROM audit_log WHERE action = 'disable_failed'")

    store.set_setting("launch_halt", "0")
    monkeypatch.setattr(TikTokAPI, "campaign_create", original_create)
    monkeypatch.setattr(TikTokAPI, "campaign_status_update", original_plain)
    original_group = TikTokAPI.adgroup_create

    def group(self, body):
        store.set_setting("launch_halt", "1")
        return original_group(self, body)

    monkeypatch.setattr(TikTokAPI, "adgroup_create", group)
    parent = _spec("R19PARENT")
    job_id = store.create_job("R19PARENT", parent, [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version="r19-parent")
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    camps = _campaigns(app, store, A, "R19PARENT")
    groups = _api(app, store).adgroup_get(A).get("list") or []
    mine = [row for row in groups if row.get("campaign_id") == camps[0]["campaign_id"]]
    assert camps[0]["operation_status"] == "DISABLE"
    assert mine and mine[0]["operation_status"] == "DISABLE"

    store.set_setting("launch_halt", "0")
    smart_spec = builder.template_to_spec(
        builder.form_to_template(
            {
                "mode": "smart_plus",
                "objective": "WEB_CONVERSIONS",
                "status": "ENABLE",
                "campaign_name": "R19SMART",
                "video_id": "v",
                "pixel_id": "7300000000000003001",
                "pixel_mode": "single",
                "ad_texts": "Noi dung",
                "landing_url": "https://example.com",
                "budget_level": "campaign",
                "budget_VND": "500000",
            }
        )
    )
    original_smart = TikTokAPI.smart_plus_campaign_create

    def smart_create(self, body):
        store.set_setting("launch_halt", "1")
        return original_smart(self, body)

    monkeypatch.setattr(TikTokAPI, "smart_plus_campaign_create", smart_create)
    job_id = store.create_job("R19SMART", smart_spec, [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False)
    app.extensions["adflow"]["jobs"]._remember_guard(job_id, smart_spec, store.get_job(job_id)["items"])
    result = app.extensions["adflow"]["jobs"].runner.call(
        store.get_job(job_id)["items"][0],
        smart_spec,
        dry_run=False,
        owner_job_id=job_id,
        on_halt=lambda: store.get_setting("launch_halt") == "1",
    )
    assert result.get("halted") is True
    assert calls["smart"] >= 1


def test_saving_an_existing_template_updates_it(client, app):
    page = client.get("/wizard").get_data(as_text=True)
    form = _wizard_form(page)
    fields = []
    for key, value in form["fields"]:
        if key == "name" and not value:
            value = "Mau goc"
        if key == "budget_VND" and not str(value or "").strip().lstrip("0"):
            value = "300000"
        if key == "pixel_id" and not value:
            value = next((opt["value"] for opt in form["selects"].get("pixel_id", []) if opt["value"]), "")
        fields.append((key, value))
    fields.append(("action", "save"))
    payload = {}
    for key, value in fields:
        payload.setdefault(key, []).append(value)
    data = {key: value[0] if len(value) == 1 else value for key, value in payload.items()}
    data["new_videos"] = (io.BytesIO(MP4), "quang-cao.mp4")
    assert client.post("/wizard", data=data, follow_redirects=False).status_code == 302
    store = app.extensions["adflow"]["store"]
    assert len(store.list_templates()) == 1
    template = store.list_templates()[0]
    edit = client.get(f"/templates/{template['id']}").get_data(as_text=True)
    form = _wizard_form(edit)
    fields = [(key, "Mau doi ten" if key == "name" else value) for key, value in form["fields"]]
    fields.append(("action", "save"))
    payload = {}
    for key, value in fields:
        payload.setdefault(key, []).append(value)
    data = {key: value[0] if len(value) == 1 else value for key, value in payload.items()}
    saved = client.post(f"/templates/{template['id']}", data=data, follow_redirects=False)
    assert saved.status_code == 302, saved.get_data(as_text=True)
    assert len(store.list_templates()) == 1
    fresh = store.get_template(template["id"])
    assert fresh["name"] == "Mau doi ten"
    assert fresh["spec"]["video_id"] == template["spec"]["video_id"]


def test_cancelled_job_does_not_block_the_next_real_run(client, app):
    store = app.extensions["adflow"]["store"]
    token = _csrf(client)
    name = "R19AGAIN"
    store.save_wizard_draft(name, _spec(name), name, "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = name
        sess["csrf"] = token
    dry = client.post("/bulk", data={"csrf": token, "enabled": A, "dry_run": "1"}, follow_redirects=False)
    dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, dry_id, "success")["status"] == "success"
    real = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    real_id = int(real.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, real_id)["status"] == "success"
    version = store.get_setting(f"job_version:{real_id}")
    store.set_setting(f"job_cancel:{real_id}", "1")
    store.update_job_status(real_id, "cancelled")
    store._write(
        "UPDATE launch_claims SET status = 'pending' WHERE version_id = ? AND advertiser_id = ?",
        (version, A),
    )
    follow = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    assert follow.status_code == 302
    fresh_id = int(follow.headers["Location"].rstrip("/").split("/")[-1])
    done = _wait(store, fresh_id)
    assert done["status"] == "success", [item.get("error") for item in done["items"]]
    assert "lượt khác" not in (done["items"][0]["error"] or "")
    body = client.get(f"/api/jobs/{fresh_id}").get_json()
    assert body["status"] == "success"
    assert body["running"] is False


def test_media_checks_happen_before_a_file_is_kept(client, app):
    store = app.extensions["adflow"]["store"]
    page = client.get("/wizard").get_data(as_text=True)
    form = _wizard_form(page)
    fields = []
    for key, value in form["fields"]:
        if key == "name" and not value:
            value = "Thieu landing"
        if key == "landing_url":
            value = ""
        if key == "pixel_id" and not value:
            value = next((opt["value"] for opt in form["selects"].get("pixel_id", []) if opt["value"]), "")
        fields.append((key, value))
    fields.append(("action", "save"))
    payload = {}
    for key, value in fields:
        payload.setdefault(key, []).append(value)
    data = {key: value[0] if len(value) == 1 else value for key, value in payload.items()}
    data["new_videos"] = (io.BytesIO(MP4), 'clip<>:"|?.mp4')
    rejected = client.post("/wizard", data=data)
    assert rejected.status_code == 200
    assert "URL" in rejected.get_data(as_text=True) or "Thiếu" in rejected.get_data(as_text=True)
    assert store.list_media() == []
    uploads = Path(app.extensions["adflow"]["config"].data_dir) / "uploads"
    assert not uploads.exists() or not any(uploads.iterdir())

    poly = b"\x00\x00\x00\x18ftypmp42" + b"<html><script>alert(1)</script>"
    fields = [(key, "Poly" if key == "name" else value) for key, value in fields if key != "action"]
    for key, value in list(fields):
        if key == "landing_url":
            fields = [(k, "https://example.com" if k == "landing_url" else v) for k, v in fields]
    fields.append(("action", "save"))
    payload = {}
    for key, value in fields:
        payload.setdefault(key, []).append(value)
    data = {key: value[0] if len(value) == 1 else value for key, value in payload.items()}
    data["new_videos"] = (io.BytesIO(poly), "poly.mp4")
    bad = client.post("/wizard", data=data)
    assert "không phải mp4" in bad.get_data(as_text=True)
    assert store.list_media() == []

    token = _csrf(client)
    uploaded = client.post(
        "/creatives/upload",
        data={"csrf": token, "file": (io.BytesIO(MP4), "quang*star?.mp4")},
        follow_redirects=True,
    )
    assert uploaded.status_code == 200
    rows = store.list_media()
    assert len(rows) == 1
    assert "<" not in rows[0]["filename"] and ":" not in rows[0]["filename"]
    page = client.get("/wizard").get_data(as_text=True)
    assert "Xoá" in page
    removed = client.post(f"/media/{rows[0]['id']}/delete", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert removed.status_code == 200
    assert store.list_media() == []
    assert "Không gắn pixel (tùy chọn)." in builder.precheck_row(
        builder.template_to_spec(builder.form_to_template({"objective": "TRAFFIC", "video_id": "v"})),
        {"advertiser_id": A, "currency": "VND"},
        [],
        [{"advertiser_id": A, "identity_id": "x", "identity_type": "TT_USER"}],
    )["warnings"]


def test_oversized_upload_has_a_readable_page(client):
    response = client.post(
        "/wizard",
        data=b"x",
        content_type="application/octet-stream",
        environ_overrides={"CONTENT_LENGTH": str(540 * 1024 * 1024)},
    )
    assert response.status_code == 413
    assert "500MB" in response.get_data(as_text=True)
