"""R38: SINGLE_VIDEO cần image_ids. Không có ảnh bìa thì lấy poster rồi tải lên. Danh tính tuỳ chỉnh tạo được từ UI."""

import io

import builder
from bulk import ensure_video_cover
from tests.test_qa_r18 import MP4, _csrf, _spec
from tiktok_api import TikTokAPI, TikTokError

A = "7200000000000002001"
JPEG = b"\xff\xd8\xff\xda\x00\x02" + b"avatar" + b"\xff\xd9"


def test_traffic_form_drops_leftover_event_without_javascript():
    template = builder.form_to_template(
        {
            "objective": "TRAFFIC",
            "optimization_goal": "CLICK",
            "optimization_event": "COMPLETE_PAYMENT",
            "campaign_name": "Camp",
            "pixel_id": "",
        }
    )
    assert template.optimization_event == ""
    assert template.as_dict()["optimization_event"] == ""


def test_posted_cover_is_sent_as_image_ids(client, app):
    token = _csrf(client, "/campaigns/new")
    page = client.post(
        "/campaigns/new",
        data={
            "csrf": token,
            "action": "save",
            "name": "Mau bia",
            "mode": "manual",
            "identity_mode": "custom",
            "objective": "TRAFFIC",
            "optimization_goal": "CLICK",
            "optimization_event": "COMPLETE_PAYMENT",
            "campaign_name": "Camp bia",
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
    store = app.extensions["adflow"]["store"]
    saved = store.list_templates()[0]["spec"]
    assert saved["optimization_event"] == ""
    assert saved["cover_media"]
    spec = builder.template_to_spec(builder.TemplateData(saved))
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token(), mode="mock")
    spec["ad"]["video_id"] = "v"
    assert ensure_video_cover(store, api, spec, A) is None
    assert spec["ad"]["image_id"]
    assert builder.payloads(A, spec)["ad"]["creatives"][0]["image_ids"] == [spec["ad"]["image_id"]]


def test_mock_rejects_single_video_without_a_cover(app):
    store = app.extensions["adflow"]["store"]
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())
    campaign = api.campaign_create({"advertiser_id": A, "campaign_name": "R38", "objective_type": "TRAFFIC"})
    group = api.adgroup_create(
        {
            "advertiser_id": A,
            "campaign_id": campaign["campaign_id"],
            "adgroup_name": "Nhom R38",
            "optimization_goal": "CLICK",
            "location_ids": ["704000000000000001"],
        }
    )
    try:
        api.ad_create(
            {
                "advertiser_id": A,
                "adgroup_id": group["adgroup_id"],
                "ad_name": "QC R38",
                "ad_format": "SINGLE_VIDEO",
                "creatives": [{"ad_format": "SINGLE_VIDEO", "video_id": "v", "ad_name": "QC R38"}],
            }
        )
        raise AssertionError("missing cover")
    except TikTokError as exc:
        assert exc.code == 40002
        assert "image_ids" in str(exc)


def test_cover_is_fetched_uploaded_and_cached(app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    uploads = []
    real = TikTokAPI.upload_image_by_url

    def spy(self, advertiser_id, image_url):
        uploads.append(image_url)
        return real(self, advertiser_id, image_url)

    monkeypatch.setattr(TikTokAPI, "upload_image_by_url", spy)
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token(), mode="mock")
    spec = {"ad": {"ad_format": "SINGLE_VIDEO", "video_id": "v", "media_id": ""}}
    assert ensure_video_cover(store, api, spec, A) is None
    assert spec["ad"]["image_id"]
    assert uploads and "cover" in uploads[0]
    again = {"ad": {"ad_format": "SINGLE_VIDEO", "video_id": "v", "media_id": ""}}
    assert ensure_video_cover(store, api, again, A) is None
    assert again["ad"]["image_id"] == spec["ad"]["image_id"]
    assert len(uploads) == 1


def test_missing_poster_does_not_abort_before_ad_create(app, monkeypatch):
    store = app.extensions["adflow"]["store"]

    def fail(*args, **kwargs):
        raise TikTokError("cover down", code=51043)

    monkeypatch.setattr(TikTokAPI, "video_info", fail)
    monkeypatch.setattr(TikTokAPI, "video_search", fail)
    monkeypatch.setattr(TikTokAPI, "video_suggestcover", fail)
    monkeypatch.setattr(TikTokAPI, "upload_image", fail)
    monkeypatch.setattr(TikTokAPI, "upload_image_by_url", fail)
    called = []
    monkeypatch.setattr(TikTokAPI, "ad_create", lambda *args, **kwargs: called.append("ad") or {"ad_ids": ["a"]})
    spec = _spec("R38COVER")
    spec["ad"]["display_name"] = "AdFlow"
    spec["ad"]["image_id"] = ""
    job_id = store.create_job("R38COVER", spec, [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version="r38-cover")
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    item = store.get_job(job_id)["items"][0]
    assert called == ["ad"]
    assert item["status"] == "success"
    assert "ảnh bìa" in ((item.get("result") or {}).get("warning") or "")


def test_identity_page_creates_a_custom_user_and_the_wizard_can_choose_it(client, app):
    token = _csrf(client, "/identities")
    page = client.get("/identities")
    text = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "display_name" in text and "avatar" in text
    created = client.post(
        "/identities",
        data={
            "csrf": token,
            "action": "create",
            "advertiser_id": A,
            "display_name": "Shop Demo",
            "avatar": (io.BytesIO(JPEG), "avatar.jpg"),
        },
        follow_redirects=True,
    )
    body = created.get_data(as_text=True)
    assert created.status_code == 200
    assert "Shop Demo" in body
    saved = [row for row in app.extensions["adflow"]["store"].list_identities(A) if row.get("display_name") == "Shop Demo"]
    assert saved and saved[0]["identity_type"] == "CUSTOMIZED_USER"
    wizard = client.get("/campaigns/new").get_data(as_text=True)
    assert 'name="custom_identity_id"' in wizard
    assert saved[0]["identity_id"] in wizard


def test_identity_create_sends_nothing_without_a_token(client, app, monkeypatch):
    import urllib.request

    store = app.extensions["adflow"]["store"]
    store.clear_token()
    monkeypatch.setattr(urllib.request, "urlopen", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("đã gửi request")))
    token = _csrf(client, "/identities")
    page = client.post(
        "/identities",
        data={
            "csrf": token,
            "action": "create",
            "advertiser_id": A,
            "display_name": "Không token",
            "avatar": (io.BytesIO(JPEG), "avatar.jpg"),
        },
        follow_redirects=True,
    )
    assert page.status_code == 200
    assert "Chưa kết nối" in page.get_data(as_text=True)
    assert not any(row.get("display_name") == "Không token" for row in store.list_identities(A))
