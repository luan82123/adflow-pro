"""R40: file Sandbox đi đúng host tài liệu, ảnh bìa lỗi không huỷ job, xoá chiến dịch phải được đánh dấu."""

import io
import os
import urllib.request
from pathlib import Path

import pytest

import builder
from appconfig import LIVE_API, LIVE_AUTH, SANDBOX_API, SANDBOX_AUTH, load_config
from bulk import ensure_video_cover
from tests.test_qa_r18 import _csrf, _spec
import mock_tiktok
from tiktok_api import TikTokAPI, TikTokError, clear_unavailable_endpoints, file_upload_id

A = "7200000000000002001"
JPEG = b"\xff\xd8\xff\xda\x00\x02" + b"cover" + b"\xff\xd9"


def test_sandbox_file_calls_stay_on_sandbox_and_live_is_unchanged(monkeypatch, tmp_path):
    monkeypatch.setenv("ADFLOW_DATA", str(tmp_path))
    monkeypatch.setenv("ADFLOW_DB", str(tmp_path / "adflow.db"))
    monkeypatch.setenv("ADFLOW_MODE", "sandbox")
    monkeypatch.setenv("ADFLOW_API_BASE", SANDBOX_API)
    monkeypatch.setenv("ADFLOW_AUTH_BASE", SANDBOX_AUTH)
    sandbox = load_config()
    assert sandbox.api_base == SANDBOX_API.rstrip("/")
    assert sandbox.auth_base == SANDBOX_AUTH.rstrip("/")
    assert sandbox.file_base == SANDBOX_API.rstrip("/")
    api = TikTokAPI(sandbox.api_base, "sandbox-token", file_base=sandbox.file_base, mode="sandbox")
    for path in (
        "/file/image/ad/upload/",
        "/file/temporarily/upload/",
        "/file/video/ad/upload/",
        "/campaign/get/",
    ):
        assert api._url(path).startswith("https://sandbox-ads.tiktok.com/open_api/v1.3/")
    monkeypatch.setenv("ADFLOW_MODE", "live")
    monkeypatch.setenv("ADFLOW_API_BASE", LIVE_API)
    monkeypatch.setenv("ADFLOW_AUTH_BASE", LIVE_AUTH)
    live = load_config()
    assert live.api_base == LIVE_API.rstrip("/")
    assert live.auth_base == LIVE_AUTH.rstrip("/")
    assert live.file_base == LIVE_API.rstrip("/")
    assert TikTokAPI(live.api_base, "live-token", file_base=live.file_base, mode="live")._url("/file/image/ad/upload/").startswith(
        "https://business-api.tiktok.com/open_api/v1.3/"
    )


def test_sandbox_token_is_never_sent_to_business_api(monkeypatch):
    token = "sandbox-token-r40-do-not-leak"
    sent = []

    def urlopen(req, timeout=None):
        sent.append((getattr(req, "full_url", ""), req.get_header("Access-token")))
        raise AssertionError("đã gửi request")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    api = TikTokAPI(SANDBOX_API, token, file_base=LIVE_API, mode="sandbox")
    with pytest.raises(TikTokError) as exc:
        api.video_info(A, "v")
    assert sent == []
    assert token not in str(exc.value)
    with pytest.raises(TikTokError) as image_exc:
        api.upload_image_by_url(A, "https://example.test/cover.jpg")
    assert sent == []
    assert token not in str(image_exc.value)


def test_sandbox_file_host_still_refuses_an_empty_token(monkeypatch):
    monkeypatch.setattr(urllib.request, "urlopen", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("đã gửi request")))
    api = TikTokAPI(SANDBOX_API, "", file_base=LIVE_API)
    with pytest.raises(TikTokError, match="Không gửi request"):
        api.video_info(A, "v")


def test_deprecated_image_upload_binds_the_file_to_the_advertiser(app, monkeypatch, tmp_path):
    monkeypatch.setenv("ADFLOW_MOCK_IMAGE_51004", "1")
    store = app.extensions["adflow"]["store"]
    base = app.extensions["adflow"]["config"].api_base
    seen = []
    real = TikTokAPI._request

    def spy(self, method, path, **kwargs):
        seen.append((method, path, (kwargs.get("body") or {}).get("upload_type")))
        return real(self, method, path, **kwargs)

    monkeypatch.setattr(TikTokAPI, "_request", spy)
    path = tmp_path / "cover.jpg"
    path.write_bytes(JPEG)
    api = TikTokAPI(base, store.read_token(), file_base=base)
    image_id = file_upload_id(api.upload_image(A, str(path)), "image_id")
    assert image_id
    assert any(path == "/file/temporarily/upload/" and upload == "FILE" for _, path, upload in seen)
    assert any(path == "/file/image/ad/upload/" and upload == "UPLOAD_BY_FILE_ID" for _, path, upload in seen)


def test_cover_failure_uses_the_suggested_frame_and_keeps_the_job(app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    monkeypatch.setattr(
        TikTokAPI,
        "video_info",
        lambda *args, **kwargs: (_ for _ in ()).throw(TikTokError("use business-api.tiktok.com", code=40010)),
    )
    monkeypatch.setattr(
        TikTokAPI,
        "video_search",
        lambda *args, **kwargs: (_ for _ in ()).throw(TikTokError("video search unavailable", code=51043)),
    )
    monkeypatch.setattr(
        TikTokAPI,
        "upload_image_by_url",
        lambda *args, **kwargs: (_ for _ in ()).throw(TikTokError("deprecated, use BindImagesToOwner", code=51004)),
    )
    monkeypatch.setattr(
        TikTokAPI,
        "video_suggestcover",
        lambda self, advertiser_id, video_id, poster_number=1: {"list": [{"id": "frame-1", "url": "https://example.test/frame.jpg", "width": 720, "height": 1280}]},
    )
    spec = _spec("R40FRAME")
    spec["ad"]["display_name"] = "AdFlow"
    job_id = store.create_job("R40FRAME", spec, [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version="r40-frame")
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    item = store.get_job(job_id)["items"][0]
    assert item["status"] == "success"
    created = (item.get("result") or {}).get("created") or {}
    assert created.get("ad_ids")
    warning = (item.get("result") or {}).get("warning") or ""
    assert "ảnh bìa" in warning or "khung" in warning


def test_cover_outage_does_not_abort_before_create_and_is_on_the_job(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]
    called = []

    def fail(*args, **kwargs):
        raise TikTokError("cover down", code=51043)

    monkeypatch.setattr(TikTokAPI, "video_info", fail)
    monkeypatch.setattr(TikTokAPI, "video_search", fail)
    monkeypatch.setattr(TikTokAPI, "video_suggestcover", fail)
    monkeypatch.setattr(TikTokAPI, "upload_image", fail)
    monkeypatch.setattr(TikTokAPI, "upload_image_by_url", fail)
    real_ad = TikTokAPI.ad_create

    def ad_create(self, body):
        called.append(body)
        creative = (body.get("creatives") or [{}])[0]
        assert not creative.get("image_ids")
        return real_ad(self, {**body, "creatives": [{**creative, "image_ids": ["img-skip"], "ad_format": "SINGLE_IMAGE"}]})

    monkeypatch.setattr(TikTokAPI, "ad_create", ad_create)
    spec = _spec("R40SKIP")
    spec["ad"]["display_name"] = "AdFlow"
    job_id = store.create_job("R40SKIP", spec, [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version="r40-skip")
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    item = store.get_job(job_id)["items"][0]
    assert called
    assert item["status"] == "success"
    page = client.get(f"/api/jobs/{job_id}").get_json()
    assert "ảnh bìa" in (page["items"][0].get("warning") or "")
    html = client.get(f"/jobs/{job_id}").get_data(as_text=True)
    assert "ảnh bìa" in html


def test_cover_cache_is_keyed_by_mode_and_advertiser(app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    uploads = []
    real = TikTokAPI.upload_image_by_url

    def spy(self, advertiser_id, image_url):
        uploads.append((advertiser_id, image_url))
        return real(self, advertiser_id, image_url)

    monkeypatch.setattr(TikTokAPI, "upload_image_by_url", spy)
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token(), mode="mock")
    spec = {"ad": {"ad_format": "SINGLE_VIDEO", "video_id": "v", "media_id": ""}, "_warnings": []}
    assert ensure_video_cover(store, api, spec, A) is None
    first = spec["ad"]["image_id"]
    again = {"ad": {"ad_format": "SINGLE_VIDEO", "video_id": "v", "media_id": ""}, "_warnings": []}
    assert ensure_video_cover(store, api, again, A) is None
    assert again["ad"]["image_id"] == first
    assert len(uploads) == 1
    assert os.environ.get("ADFLOW_MODE") == "mock"
    config = app.extensions["adflow"]["config"]
    config.mode = "live"
    switched = TikTokAPI(config.api_base, store.read_token(), file_base=config.file_base, mode=config.mode)
    other = {"ad": {"ad_format": "SINGLE_VIDEO", "video_id": "v", "media_id": ""}, "_warnings": []}
    assert ensure_video_cover(store, switched, other, A) is None
    assert store.get_media_cover("mock:video:v", A) == first
    assert store.get_media_cover("live:video:v", A) == other["ad"]["image_id"]
    assert other["ad"]["image_id"] != first
    assert os.environ.get("ADFLOW_MODE") == "mock"


def test_dry_run_warning_shows_on_the_job(app, client, monkeypatch):
    monkeypatch.setenv("ADFLOW_MODE", "mock")
    monkeypatch.setenv("ADFLOW_MOCK_TOOL_404", "1")
    store = app.extensions["adflow"]["store"]
    config = app.extensions["adflow"]["config"]
    config.mode = "sandbox"
    store.save_token(store.read_token() or "mock-token", [A], "sandbox")
    spec = _spec("R40DRY")
    spec["ad"]["image_id"] = "img-dry"
    spec["ad"]["video_id"] = ""
    job_id = store.create_job("R40DRY", spec, [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=True)
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    config.mode = "mock"
    body = client.get(f"/api/jobs/{job_id}").get_json()
    warning = body["items"][0].get("warning") or ""
    assert "404" in warning or "interest" in warning or "vùng" in warning
    html = client.get(f"/jobs/{job_id}").get_data(as_text=True)
    assert warning[:24] in html


def test_delete_requires_the_irreversible_checkbox(client, app):
    store = app.extensions["adflow"]["store"]
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())
    campaign = api.campaign_create({"advertiser_id": A, "campaign_name": "R40DEL", "objective_type": "TRAFFIC"})
    campaign_id = campaign["campaign_id"]
    job_id = store.create_job("R40DEL", _spec("R40DEL"), [{"advertiser_id": A, "overrides": {}}], dry_run=True)
    item_id = store.get_job(job_id)["items"][0]["id"]
    store.update_item(item_id, "failed", result={"created": {"campaign_id": campaign_id, "adgroup_id": "", "ad_ids": []}})
    token = _csrf(client, f"/jobs/{job_id}")
    page = client.get(f"/jobs/{job_id}").get_data(as_text=True)
    assert 'name="irreversible"' in page
    assert "Tôi hiểu thao tác này không hoàn tác được" in page
    assert "window.confirm(" in page
    assert 'name="confirm" value="1"' not in page
    denied = client.post(
        f"/jobs/{job_id}/campaigns/delete",
        data={"csrf": token, "advertiser_id": A, "campaign_id": campaign_id},
    )
    assert denied.status_code == 400
    assert "Tôi hiểu thao tác này không hoàn tác được" in denied.get_data(as_text=True)
    ok = client.post(
        f"/jobs/{job_id}/campaigns/delete",
        data={"csrf": token, "irreversible": "1", "advertiser_id": A, "campaign_id": campaign_id},
        follow_redirects=True,
    )
    assert ok.status_code == 200
    assert "Đã gửi lệnh xoá" in ok.get_data(as_text=True)


def test_sandbox_cover_uses_the_local_file_and_logs_attempts(app, monkeypatch, tmp_path):
    monkeypatch.setenv("ADFLOW_MOCK_IMAGE_51004", "1")
    monkeypatch.setenv("ADFLOW_MOCK_FILE_READ_40010", "1")
    store = app.extensions["adflow"]["store"]
    config = app.extensions["adflow"]["config"]
    config.mode = "sandbox"
    token = store.read_token()
    seen = []
    real = TikTokAPI._request

    def spy(self, method, path, **kwargs):
        seen.append(path)
        assert self.access_token != token or "business-api.tiktok.com" not in self._url(path)
        return real(self, method, path, **kwargs)

    monkeypatch.setattr(TikTokAPI, "_request", spy)
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(JPEG)
    media_id = store.add_media("cover.jpg", len(JPEG), str(cover), "", "image")
    spec = _spec("R40FILE")
    spec["ad"]["display_name"] = "AdFlow"
    spec["ad"]["cover_media"] = str(media_id)
    spec["ad"]["image_id"] = ""
    api = TikTokAPI(config.api_base, token, file_base=config.file_base, mode=config.mode)
    assert ensure_video_cover(store, api, spec, A) is None
    assert spec["ad"]["image_id"]
    assert "/file/video/ad/info/" not in seen
    assert "/file/video/ad/search/" not in seen
    assert "/file/video/suggestcover/" not in seen
    assert "/file/image/ad/upload/" in seen
    assert "/file/temporarily/upload/" in seen
    warning = " ".join(spec.get("_warnings") or [])
    assert "51004" in warning and "request_id" in warning
    assert token not in warning


def test_mock_file_reads_return_40010_when_asked(app, monkeypatch):
    monkeypatch.setenv("ADFLOW_MOCK_FILE_READ_40010", "1")
    store = app.extensions["adflow"]["store"]
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token(), mode="mock")
    for call in (
        lambda: api.video_info(A, "v"),
        lambda: api.video_search(A, "v"),
        lambda: api.video_suggestcover(A, "v", 1),
    ):
        with pytest.raises(TikTokError) as exc:
            call()
        assert exc.value.code == 40010


def test_unbound_material_is_vietnamese_and_still_disables(app, monkeypatch):
    monkeypatch.setenv("ADFLOW_MOCK_AD_BINDING_51004", "1")
    store = app.extensions["adflow"]["store"]

    def fail(*args, **kwargs):
        raise TikTokError("cover down", code=51043)

    monkeypatch.setattr(TikTokAPI, "video_info", fail)
    monkeypatch.setattr(TikTokAPI, "video_search", fail)
    monkeypatch.setattr(TikTokAPI, "video_suggestcover", fail)
    monkeypatch.setattr(TikTokAPI, "upload_image", fail)
    monkeypatch.setattr(TikTokAPI, "upload_image_by_url", fail)
    disabled = []
    real = TikTokAPI.campaign_status_update

    def spy(self, advertiser_id, ids, status):
        disabled.append((list(ids), status))
        return real(self, advertiser_id, ids, status)

    monkeypatch.setattr(TikTokAPI, "campaign_status_update", spy)
    spec = _spec("R40BIND")
    spec["ad"]["display_name"] = "AdFlow"
    spec["ad"]["image_id"] = ""
    job_id = store.create_job("R40BIND", spec, [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version="r40-bind")
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    item = store.get_job(job_id)["items"][0]
    assert item["status"] == "failed"
    error = item.get("error") or ""
    assert "ảnh bìa" in error or "chưa gắn" in error
    assert "CheckMaterialBinding" not in error
    created = (item.get("result") or {}).get("created") or {}
    assert created.get("campaign_id")
    assert any(status == "DISABLE" and created["campaign_id"] in ids for ids, status in disabled)
    late = store._one("SELECT id FROM late_reconcile WHERE version_id = ?", ("r40-bind",))
    assert late


def test_staff_cannot_delete_a_campaign(client, app):
    from security import hash_password

    store = app.extensions["adflow"]["store"]
    store.upsert_user("staff40@x.vn", hash_password("Staff@123"), "staff")
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())
    campaign = api.campaign_create({"advertiser_id": A, "campaign_name": "R40STAFF", "objective_type": "TRAFFIC"})
    campaign_id = campaign["campaign_id"]
    job_id = store.create_job("R40STAFF", _spec("R40STAFF"), [{"advertiser_id": A, "overrides": {}}], dry_run=True)
    item_id = store.get_job(job_id)["items"][0]["id"]
    store.update_item(item_id, "failed", result={"created": {"campaign_id": campaign_id, "adgroup_id": "", "ad_ids": []}})
    token = _csrf(client, "/login")
    client.post("/login", data={"csrf": token, "email": "staff40@x.vn", "password": "Staff@123"}, follow_redirects=False)
    page = client.get(f"/jobs/{job_id}").get_data(as_text=True)
    assert 'name="irreversible"' not in page
    with client.session_transaction() as sess:
        token = sess["csrf"]
    denied = client.post(
        f"/jobs/{job_id}/campaigns/delete",
        data={"csrf": token, "irreversible": "1", "advertiser_id": A, "campaign_id": campaign_id},
    )
    assert denied.status_code == 403


def test_cover_upload_404_does_not_block_the_job(client, app, monkeypatch):
    monkeypatch.setenv("ADFLOW_MOCK_IMAGE_51004", "1")
    monkeypatch.setenv("ADFLOW_MOCK_TEMP_UPLOAD_404", "1")
    monkeypatch.setenv("ADFLOW_MOCK_AD_BINDING_51004", "1")
    mock_tiktok.STATE["temp_upload_404"] = 0
    clear_unavailable_endpoints()
    store = app.extensions["adflow"]["store"]
    try:
        token = _csrf(client, "/campaigns/new")
        page = client.post(
            "/campaigns/new",
            data={
                "csrf": token,
                "action": "save",
                "name": "Mau 404",
                "mode": "manual",
                "identity_mode": "custom",
                "objective": "TRAFFIC",
                "optimization_goal": "CLICK",
                "campaign_name": "Camp 404",
                "adgroup_name": "Nhom",
                "ad_texts": "Xem ngay",
                "landing_url": "https://shop.example/san-pham",
                "budget_VND": "300000",
                "video_id": "v",
                "new_cover": (io.BytesIO(JPEG), "cover.jpg"),
            },
            follow_redirects=True,
        )
        assert page.status_code == 200
        assert "Đã lưu mẫu" in page.get_data(as_text=True)
        saved = store.list_templates()[0]["spec"]
        assert saved["cover_media"]
        spec = builder.template_to_spec(builder.TemplateData(saved))
        spec["ad"]["display_name"] = "AdFlow"
        spec["ad"]["image_id"] = ""

        def fail(*args, **kwargs):
            raise TikTokError("cover down", code=40010)

        monkeypatch.setattr(TikTokAPI, "video_info", fail)
        monkeypatch.setattr(TikTokAPI, "video_search", fail)
        monkeypatch.setattr(TikTokAPI, "video_suggestcover", fail)
        monkeypatch.setattr(TikTokAPI, "upload_image_by_url", fail)
        disabled = []
        real = TikTokAPI.campaign_status_update

        def spy(self, advertiser_id, ids, status):
            disabled.append((list(ids), status))
            return real(self, advertiser_id, ids, status)

        monkeypatch.setattr(TikTokAPI, "campaign_status_update", spy)
        job_id = store.create_job(
            "R40-404",
            spec,
            [{"advertiser_id": A, "overrides": {"_item_index": 0}}],
            dry_run=False,
            launch_version="r40-404",
        )
        app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
        item = store.get_job(job_id)["items"][0]
        warning = (item.get("result") or {}).get("warning") or ""
        assert item["status"] == "failed"
        assert "ảnh bìa" in (item.get("error") or "") or "chưa gắn" in (item.get("error") or "")
        assert "404" in warning
        assert "51004" in warning and "request_id" in warning
        created = (item.get("result") or {}).get("created") or {}
        assert created.get("campaign_id")
        assert any(status == "DISABLE" and created["campaign_id"] in ids for ids, status in disabled)
        assert store._one("SELECT id FROM late_reconcile WHERE version_id = ?", ("r40-404",))
        assert mock_tiktok.STATE.get("temp_upload_404") == 1
    finally:
        clear_unavailable_endpoints()


def test_windows_build_uses_a_local_venv_and_fails_if_the_exe_is_missing():
    text = Path("build_windows.bat").read_text(encoding="utf-8")
    lowered = text.lower()
    assert "--add-data" not in lowered
    assert ".venv" in lowered
    assert "pyinstaller --noconfirm adflow.sold.spec" in lowered
    assert "dist\\adflowpro.exe" in lowered
    assert "exit /b 1" in lowered
    assert "py -3 -m pip install" not in lowered
