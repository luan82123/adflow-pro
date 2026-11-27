"""R36: TikTok trả data tải video là một list. Dict cũ vẫn được nhận. List rỗng không được 500 hay ghi id rỗng."""

import io

from bulk import ensure_account_video
from tests.test_qa_r18 import MP4, _csrf
from tiktok_api import TikTokAPI

VIDEO_ID = "v10033g50000dc0s91nog65mfjmit6pg"
JPEG = b"\xff\xd8\xff\xda\x00\x02" + b"cover" + b"\xff\xd9"


def _post_video(client, filename="clip.mp4"):
    token = _csrf(client, "/campaigns/new")
    return client.post(
        "/campaigns/new",
        data={
            "csrf": token,
            "action": "save",
            "name": "Mau video",
            "mode": "manual",
            "identity_mode": "custom",
            "objective": "TRAFFIC",
            "campaign_name": "Camp list",
            "adgroup_name": "Nhom",
            "ad_texts": "Xem ngay",
            "landing_url": "https://shop.example/san-pham",
            "budget_VND": "300000",
            "new_videos": (io.BytesIO(MP4), filename),
        },
        follow_redirects=True,
    )


def test_list_upload_saves_media_and_draft(client, app, monkeypatch):
    monkeypatch.setattr(TikTokAPI, "upload_video", lambda self, advertiser_id, path: [{"video_id": VIDEO_ID}])
    page = _post_video(client)
    assert page.status_code == 200
    assert "Internal Server Error" not in page.get_data(as_text=True)
    store = app.extensions["adflow"]["store"]
    media = store.list_media()
    assert media and media[-1]["video_id"] == VIDEO_ID
    templates = store.list_templates()
    assert templates and templates[-1]["spec"].get("video_id") == VIDEO_ID
    with client.session_transaction() as sess:
        draft_id = sess.get("wizard_draft_id")
    draft = store.get_wizard_draft(draft_id)
    assert draft["spec"]["campaign"]["campaign_name"] == "Camp list"
    assert draft["spec"]["ad"]["video_id"] == VIDEO_ID


def test_empty_upload_list_is_an_error_and_writes_nothing(client, app, monkeypatch):
    monkeypatch.setattr(TikTokAPI, "upload_video", lambda self, advertiser_id, path: [])
    store = app.extensions["adflow"]["store"]
    media_before = len(store.list_media())
    templates_before = len(store.list_templates())
    drafts_before = len(store._all("SELECT id FROM wizard_drafts"))
    page = _post_video(client, "empty.mp4")
    text = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "Internal Server Error" not in text
    assert "danh sách rỗng" in text
    assert len(store.list_media()) == media_before
    assert len(store.list_templates()) == templates_before
    assert len(store._all("SELECT id FROM wizard_drafts")) == drafts_before
    assert "Camp list" in text


def test_dict_upload_still_saves_media_and_draft(client, app, monkeypatch):
    monkeypatch.setattr(TikTokAPI, "upload_video", lambda self, advertiser_id, path: {"video_id": "vid-dict"})
    page = _post_video(client, "dict.mp4")
    assert page.status_code == 200
    store = app.extensions["adflow"]["store"]
    assert store.list_media()[-1]["video_id"] == "vid-dict"
    with client.session_transaction() as sess:
        draft = store.get_wizard_draft(sess["wizard_draft_id"])
    assert draft["spec"]["ad"]["video_id"] == "vid-dict"


def test_unexpected_upload_shape_flashes_and_keeps_the_draft(client, app, monkeypatch):
    monkeypatch.setattr(TikTokAPI, "upload_video", lambda self, advertiser_id, path: "not-a-record")
    store = app.extensions["adflow"]["store"]
    media_before = len(store.list_media())
    page = _post_video(client, "bad.mp4")
    text = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "Internal Server Error" not in text
    assert "không đúng định dạng" in text
    assert len(store.list_media()) == media_before
    with client.session_transaction() as sess:
        draft = store.get_wizard_draft(sess.get("wizard_draft_id"))
    assert draft["name"] == "Mau video" or draft["spec"]["campaign"]["campaign_name"] == "Camp list"


def test_missing_video_id_is_not_saved(client, app, monkeypatch):
    monkeypatch.setattr(TikTokAPI, "upload_video", lambda self, advertiser_id, path: {"video_cover_url": "x"})
    store = app.extensions["adflow"]["store"]
    before = len(store.list_media())
    page = _post_video(client, "noid.mp4")
    assert page.status_code == 200
    assert "không trả video_id" in page.get_data(as_text=True)
    assert len(store.list_media()) == before


def test_mock_video_upload_returns_a_list_and_image_stays_a_dict(app):
    store = app.extensions["adflow"]["store"]
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())
    folder = app.extensions["adflow"]["config"].data_dir / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    video = folder / "shape.mp4"
    image = folder / "shape.jpg"
    video.write_bytes(MP4)
    image.write_bytes(JPEG)
    advertiser = store.list_accounts()[0]["advertiser_id"]
    uploaded = api.upload_video(advertiser, str(video))
    assert isinstance(uploaded, list) and uploaded[0]["video_id"]
    bound = api.upload_video_by_id(advertiser, "v")
    assert isinstance(bound, list) and bound[0]["video_id"]
    picture = api.upload_image(advertiser, str(image))
    assert isinstance(picture, dict) and picture["image_id"]
    from tiktok_api import file_upload_id

    assert file_upload_id(uploaded, "video_id") == uploaded[0]["video_id"]
    assert file_upload_id(picture, "image_id") == picture["image_id"]
    assert file_upload_id([picture], "image_id") == picture["image_id"]


def test_image_list_and_dict_do_not_save_an_empty_id(client, app, monkeypatch):
    token = _csrf(client, "/creatives")
    store = app.extensions["adflow"]["store"]
    monkeypatch.setattr(TikTokAPI, "upload_image", lambda self, advertiser_id, path: [{"image_id": "img-list"}])
    listed = client.post(
        "/creatives/upload",
        data={"csrf": token, "file": (io.BytesIO(JPEG), "cover.jpg")},
        follow_redirects=True,
    )
    assert listed.status_code == 200
    assert store.list_media()[-1]["video_id"] == "img-list"
    monkeypatch.setattr(TikTokAPI, "upload_image", lambda self, advertiser_id, path: [])
    before = len(store.list_media())
    other = b"\xff\xd8\xff\xda\x00\x02" + b"empty-image" + b"\xff\xd9"
    empty = client.post(
        "/creatives/upload",
        data={"csrf": token, "file": (io.BytesIO(other), "empty.jpg")},
        follow_redirects=True,
    )
    assert empty.status_code == 200
    assert "danh sách rỗng" in empty.get_data(as_text=True)
    assert len(store.list_media()) == before


def test_launch_accepts_a_video_upload_list(app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    path = app.extensions["adflow"]["config"].data_dir / "uploads" / "launch.mp4"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(MP4)
    media_id = store.add_media("launch.mp4", len(MP4), str(path), "", "video")
    spec = {"ad": {"media_id": str(media_id), "video_id": ""}}
    advertiser = store.list_accounts()[0]["advertiser_id"]
    monkeypatch.setattr(TikTokAPI, "upload_video", lambda self, advertiser_id, path: [{"video_id": "v-launch"}])
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())
    assert ensure_account_video(store, api, spec, advertiser) is None
    assert spec["ad"]["video_id"] == "v-launch"
    monkeypatch.setattr(TikTokAPI, "upload_video", lambda self, advertiser_id, path: [])
    spec["ad"]["video_id"] = ""
    store._write("DELETE FROM media_videos WHERE media_id = ?", (media_id,))
    error = ensure_account_video(store, api, spec, advertiser)
    assert error and "danh sách rỗng" in error
    assert store.get_media_video(media_id, advertiser) == ""
