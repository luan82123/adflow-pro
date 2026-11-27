"""QL-28 phần B: quảng cáo ảnh = carousel (ảnh + nhạc). Ảnh đơn chỉ Pangle. Không đụng tiền."""

import time

import pytest

import builder
import bulk
import mock_tiktok
from tests.test_taothat_rc import _form, _job_from, _open_mapping, _start
from tiktok_api import TikTokAPI

HN = "7200000000000002001"


def _store_api(app):
    store = app.extensions["adflow"]["store"]
    config = app.extensions["adflow"]["config"]
    return store, TikTokAPI(config.api_base, store.read_token(), mode="mock")


def _images(store, tmp_path, n=2):
    ids = []
    for i in range(n):
        path = tmp_path / f"anh-{i}.png"
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes([i]) * 64)
        ids.append(str(store.add_media(f"anh-{i}.png", 72, str(path), "", "image", "", f"hash{i}")))
    return ids


def _spec(**extra):
    base = {"ad_format": "CAROUSEL_ADS", "music_id": "MUSIC_1"}
    base.update(extra)
    form = _form(**{k: v for k, v in base.items() if k not in ("carousel_media",)})
    data = builder.form_to_template(form)
    data.carousel_media = list(extra.get("carousel_media", ["1", "2"]))
    return builder.template_to_spec(data)


def test_carousel_validation_rules():
    assert not [e for e in builder.validate(_spec()) if "carousel" in e.lower()]
    assert any("ít nhất 1 ảnh" in e for e in builder.validate(_spec(carousel_media=[])))
    assert any("tối đa 35" in e for e in builder.validate(_spec(carousel_media=[str(i) for i in range(36)])))
    assert any("chọn nhạc" in e for e in builder.validate(_spec(music_id="")))
    assert not any("video" in e.lower() for e in builder.validate(_spec())), "carousel không cần video"


def test_carousel_payload_has_images_and_music_and_no_video():
    spec = _spec()
    spec["ad"]["image_ids"] = ["IMG_A", "IMG_B"]
    ad = builder.payloads(HN, spec)["ad"]
    creative = ad["creatives"][0]
    assert creative["ad_format"] == "CAROUSEL_ADS"
    assert creative["image_ids"] == ["IMG_A", "IMG_B"] and creative["music_id"] == "MUSIC_1"
    assert "video_id" not in creative
    info = ad["creative_list"][0]["creative_info"]
    assert [x["web_uri"] for x in info["image_info"]] == ["IMG_A", "IMG_B"] and info["music_info"]["music_id"] == "MUSIC_1"


def test_single_image_only_on_pangle():
    spec = builder.template_to_spec(builder.form_to_template(_form()))
    spec["ad"]["ad_format"] = "SINGLE_IMAGE"
    spec["ad"]["image_id"] = "IMG"
    spec["adgroup"]["placement_type"] = "PLACEMENT_TYPE_NORMAL"
    spec["adgroup"]["placements"] = ["PLACEMENT_TIKTOK"]
    assert any("Pangle" in e for e in builder.validate(spec))
    spec["adgroup"]["placements"] = ["PLACEMENT_PANGLE"]
    assert not any("Pangle" in e for e in builder.validate(spec))


def test_video_templates_are_unchanged():
    spec = builder.template_to_spec(builder.form_to_template(_form()))
    assert spec["ad"]["ad_format"] == "SINGLE_VIDEO" and spec["ad"]["video_id"] == "v1"
    creative = builder.payloads(HN, spec)["ad"]["creatives"][0]
    assert creative.get("video_id") == "v1" and "music_id" not in creative


def test_images_upload_per_account_and_are_reused(app, tmp_path, monkeypatch):
    store, api = _store_api(app)
    media = _images(store, tmp_path)
    calls = []
    real = TikTokAPI.upload_image_file

    def spy(self, adv, path):
        calls.append((adv, path))
        return real(self, adv, path)

    monkeypatch.setattr(TikTokAPI, "upload_image_file", spy)
    spec = _spec(carousel_media=media)
    assert bulk.ensure_carousel_images(store, api, spec, HN) is None
    assert len(spec["ad"]["image_ids"]) == 2 and len(calls) == 2
    again = _spec(carousel_media=media)
    assert bulk.ensure_carousel_images(store, api, again, HN) is None
    assert len(calls) == 2, "đã tải cho TK này thì dùng lại"
    other = _spec(carousel_media=media)
    bulk.ensure_carousel_images(store, api, other, "7200000000000002003")
    assert len(calls) == 4, "TK khác phải tải riêng"


def test_missing_image_file_stops_the_account(app, tmp_path):
    store, api = _store_api(app)
    media = _images(store, tmp_path, 1)
    (tmp_path / "anh-0.png").unlink()
    error = bulk.ensure_carousel_images(store, api, _spec(carousel_media=media), HN)
    assert error and "Không thấy file" in error


def test_music_route(client):
    data = client.get("/api/music").get_json()
    assert data["ok"] and [m["music_id"] for m in data["musics"]] == ["MUSIC_1", "MUSIC_2"]


def test_template_page_has_format_selector(client):
    page = client.get("/campaigns/new").get_data(as_text=True)
    assert 'name="ad_format"' in page and 'id="carousel-block"' in page and 'name="music_id"' in page


def test_run_real_creates_a_carousel_with_account_image_ids(client, app, tmp_path):
    store = app.extensions["adflow"]["store"]
    media = _images(store, tmp_path)
    form = _form(ad_format="CAROUSEL_ADS", music_id="MUSIC_1", optimization_event="COMPLETE_PAYMENT")
    data = builder.form_to_template(form)
    data.carousel_media = media
    tid = store.save_template("Mẫu ảnh", data.as_dict())
    token, _ = _open_mapping(client, store, tid, [HN])
    job = _job_from(_start(client, token, HN), store)
    deadline = time.time() + 8
    while time.time() < deadline:
        fresh = store.get_job(job["id"])
        if fresh and fresh["status"] in ("success", "failed", "partial"):
            job = fresh
            break
        time.sleep(0.05)
    assert job["status"] == "success", (job.get("items") or [{}])[0].get("error")
    before = len(mock_tiktok.STATE.get("carousel_creates") or [])
    client.post(f"/jobs/{job['id']}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    deadline = time.time() + 10
    while time.time() < deadline and len(mock_tiktok.STATE.get("carousel_creates") or []) <= before:
        time.sleep(0.05)
    made = (mock_tiktok.STATE.get("carousel_creates") or [])[before:]
    assert made and made[0]["advertiser_id"] == HN and len(made[0]["image_ids"]) == 2 and made[0]["music_id"] == "MUSIC_1"
