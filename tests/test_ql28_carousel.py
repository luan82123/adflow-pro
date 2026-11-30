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
    # Không chọn nhạc không còn là lỗi: để AUTO, lúc tạo app lấy nhạc TikTok gợi ý theo ảnh.
    assert not [e for e in builder.validate(_spec(music_id="")) if "nhạc" in e]
    assert not [e for e in builder.validate(_spec(music_id=builder.MUSIC_AUTO)) if "nhạc" in e]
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

    def spy(self, adv, path, *rest):
        calls.append((adv, path))
        return real(self, adv, path, *rest)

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


def test_music_route_sends_search_type(client):
    before = len(mock_tiktok.STATE.get("music_calls") or [])
    data = client.get("/api/music").get_json()
    assert data["ok"] and [m["music_id"] for m in data["musics"]] == ["MUSIC_1", "MUSIC_2"], "gộp & bỏ trùng"
    calls = (mock_tiktok.STATE.get("music_calls") or [])[before:]
    assert [c["search_type"] for c in calls] == ["SEARCH_BY_LIKED", "SEARCH_BY_HISTORY"]
    assert not any(c["search_type"] == "SEARCH_BY_SOURCE" for c in calls), "nhạc tự tải chỉ thuộc 1 TK"


def test_music_route_keyword_search(client):
    before = len(mock_tiktok.STATE.get("music_calls") or [])
    assert client.get("/api/music?q=vui").get_json()["ok"]
    calls = (mock_tiktok.STATE.get("music_calls") or [])[before:]
    assert calls == [{"search_type": "SEARCH_BY_KEYWORD", "filtering": {"keyword": "vui"}}]


def test_music_list_requires_known_search_type(app):
    _, api = _store_api(app)
    with pytest.raises(ValueError):
        api.music_list(HN, "BOGUS")


def test_auto_music_uses_recommendation_from_account_images(app):
    _, api = _store_api(app)
    spec = _spec(music_id="AUTO")
    spec["ad"]["image_ids"] = ["IMG_A", "IMG_B"]
    before = len(mock_tiktok.STATE.get("music_calls") or [])
    assert bulk.ensure_carousel_music(api, spec, HN) is None
    assert spec["ad"]["music_id"] == "MUSIC_REC"
    call = (mock_tiktok.STATE.get("music_calls") or [])[before:][0]
    assert call["search_type"] == "SEARCH_BY_RECOMMEND" and len(call["filtering"]["image_urls"]) == 2
    # Nhạc đã chọn cụ thể thì giữ nguyên, không gọi gợi ý.
    fixed = _spec(music_id="MUSIC_2")
    fixed["ad"]["image_ids"] = ["IMG_A"]
    assert bulk.ensure_carousel_music(api, fixed, HN) is None and fixed["ad"]["music_id"] == "MUSIC_2"


def test_auto_music_single_image_carousel(app):
    """Ads Manager cho carousel 1 ảnh; gợi ý nhạc của TikTok cần 2–35 link nên gửi lặp link đó."""
    _, api = _store_api(app)
    spec = _spec(music_id="AUTO")
    spec["ad"]["image_ids"] = ["IMG_A"]
    before = len(mock_tiktok.STATE.get("music_calls") or [])
    assert bulk.ensure_carousel_music(api, spec, HN) is None
    assert spec["ad"]["music_id"] == "MUSIC_REC"
    call = (mock_tiktok.STATE.get("music_calls") or [])[before:][0]
    urls = call["filtering"]["image_urls"]
    assert len(urls) == 2 and urls[0] == urls[1]


def test_auto_music_falls_back_to_liked_when_recommend_fails(app, monkeypatch):
    _, api = _store_api(app)
    real = api.music_list

    def flaky(adv, search_type="SEARCH_BY_LIKED", **kw):
        if search_type == "SEARCH_BY_RECOMMEND":
            raise bulk.TikTokError("image not carousel usable")
        return real(adv, search_type, **kw)

    monkeypatch.setattr(api, "music_list", flaky)
    spec = _spec(music_id="AUTO")
    spec["ad"]["image_ids"] = ["IMG_A", "IMG_B"]
    assert bulk.ensure_carousel_music(api, spec, HN) is None
    assert spec["ad"]["music_id"] == "MUSIC_1"


def test_single_image_carousel_is_valid():
    spec = _spec(music_id="AUTO")
    spec["ad"]["image_ids"] = ["IMG_A"]
    assert not [e for e in builder.validate(spec) if "carousel" in e.lower()]


def test_auto_music_falls_back_to_keyword_library(app, monkeypatch):
    """TK mới: gợi ý/đã thích/gần đây đều rỗng → lấy nhạc thư viện theo từ khoá trung tính."""
    _, api = _store_api(app)
    real = api.music_list

    def only_keyword(adv, search_type="SEARCH_BY_LIKED", **kw):
        if search_type != "SEARCH_BY_KEYWORD":
            return {"musics": []}
        return real(adv, search_type, **kw)

    monkeypatch.setattr(api, "music_list", only_keyword)
    spec = _spec(music_id="AUTO")
    spec["ad"]["image_ids"] = ["IMG_A"]
    assert bulk.ensure_carousel_music(api, spec, HN) is None
    assert spec["ad"]["music_id"] == "MUSIC_1"


def test_carousel_identity_skips_auth_code():
    """Lượt chạy #4 thật: TKQC có AUTH_CODE («Tài Khoản Đã Xoá») đứng trước BC_AUTH_TT → TikTok báo
    «The selected TikTok post doesn't match your identity». Carousel phải dùng TT_USER/BC_AUTH_TT."""
    ids = [
        {"advertiser_id": HN, "identity_type": "AUTH_CODE", "identity_id": "AC1"},
        {"advertiser_id": HN, "identity_type": "BC_AUTH_TT", "identity_id": "BC1", "identity_authorized_bc_id": "BCX"},
    ]
    spec = _spec(music_id="AUTO")
    got = builder.resolve_identity(spec, {"advertiser_id": HN}, ids)
    assert got["identity_type"] == "BC_AUTH_TT" and got["identity_id"] == "BC1"
    # Dòng lưu AUTH_CODE (vd «Chạy lại» lượt cũ) → carousel chuyển sang tài khoản liên kết.
    got = builder.resolve_identity(spec, {"advertiser_id": HN}, ids, posted="AUTH_CODE|AC1")
    assert got["identity_type"] == "BC_AUTH_TT"
    err = builder.resolve_identity(spec, {"advertiser_id": HN}, ids[:1], posted="AUTH_CODE|AC1")
    assert isinstance(err, str) and "AUTH_CODE" in err
    # Chỉ có AUTH_CODE → carousel báo lỗi; video vẫn dùng được như cũ.
    only = ids[:1]
    assert isinstance(builder.resolve_identity(spec, {"advertiser_id": HN}, only), str)
    video = {"ad": {"ad_format": "SINGLE_VIDEO"}}
    assert builder.resolve_identity(video, {"advertiser_id": HN}, only)["identity_type"] == "AUTH_CODE"
    # Video có cả hai → ưu tiên BC_AUTH_TT.
    assert builder.resolve_identity(video, {"advertiser_id": HN}, ids)["identity_type"] == "BC_AUTH_TT"


def test_auto_music_without_suggestion_stops_the_account(app, monkeypatch):
    _, api = _store_api(app)
    monkeypatch.setenv("ADFLOW_MOCK_MUSIC_EMPTY", "1")
    spec = _spec(music_id="")
    spec["ad"]["image_ids"] = ["IMG_A"]
    error = bulk.ensure_carousel_music(api, spec, HN)
    assert error and "chọn nhạc cụ thể" in error and spec["ad"]["music_id"] == ""


def test_auto_is_never_sent_as_music_id():
    spec = _spec(music_id="AUTO")
    spec["ad"]["image_ids"] = ["IMG_A"]
    ad = builder.payloads(HN, spec)["ad"]
    assert "music_id" not in ad["creatives"][0]
    assert "music_info" not in ad["creative_list"][0]["creative_info"]


def test_template_page_has_format_selector(client):
    page = client.get("/campaigns/new").get_data(as_text=True)
    assert 'name="ad_format"' in page and 'id="carousel-block"' in page and 'name="music_id"' in page
    assert '<option value="AUTO" selected' in page, "mặc định: nhạc tự động"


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


def test_run_real_carousel_with_auto_music(client, app, tmp_path):
    store = app.extensions["adflow"]["store"]
    media = _images(store, tmp_path)
    form = _form(ad_format="CAROUSEL_ADS", music_id="AUTO", optimization_event="COMPLETE_PAYMENT")
    data = builder.form_to_template(form)
    data.carousel_media = media
    tid = store.save_template("Mẫu ảnh tự nhạc", data.as_dict())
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
    assert made and made[0]["music_id"] == "MUSIC_REC"


def _real_image(store, tmp_path, name, size, fmt="JPEG"):
    from PIL import Image

    path = tmp_path / name
    Image.new("RGB", size, (200, 30, 60)).save(path, fmt)
    return str(store.add_media(name, path.stat().st_size, str(path), "", "image", "", "h-" + name))


def test_wrong_ratio_image_is_padded_before_upload(app, tmp_path, monkeypatch):
    """Lỗi thật: «This image's ratio isn't supported» sau khi đã tạo chiến dịch và nhóm QC."""
    from PIL import Image

    import imagefit

    store, api = _store_api(app)
    sent = []
    real = TikTokAPI.upload_image_file

    def spy(self, adv, path, *rest):
        sent.append(path)
        return real(self, adv, path, *rest)

    monkeypatch.setattr(TikTokAPI, "upload_image_file", spy)
    good = _real_image(store, tmp_path, "vuong.jpg", (800, 800))
    odd = _real_image(store, tmp_path, "dien-thoai.jpg", (1080, 1350))  # 4:5 — TikTok carousel không nhận
    spec = _spec(carousel_media=[good, odd])
    assert bulk.ensure_carousel_images(store, api, spec, HN) is None
    # 3.0.9: ảnh gửi TikTok luôn đúng cỡ carousel chuẩn. Trước đây giữ cỡ lớn hơn «để nét» và ảnh máy ảnh
    # bị TikTok từ chối «Exceeds maximum image resolution» (test_v309_carousel_resolution.py).
    with Image.open(sent[0]) as square:
        assert square.size == (640, 640), "ảnh vuông 800x800 thu về 640x640"
    with Image.open(sent[1]) as fixed:
        w, h = fixed.size
    assert (w, h) in {(t[0], t[1]) for t in imagefit.TARGETS}
    assert (w, h) == (640, 640), "4:5 gần vuông nhất: thêm nền hai bên, đúng cỡ 640x640"
    assert any("nền mờ" in note for note in spec.get("_warnings", []))


def test_duplicate_material_name_retries_with_a_new_name(app, tmp_path, monkeypatch):
    """Lỗi thật: «Không tải được ảnh carousel lên tài khoản: Duplicate material name.»"""
    from tiktok_api import TikTokError

    store, api = _store_api(app)
    names = []
    real = TikTokAPI.upload_image_file

    def picky(self, adv, path, file_name=None):
        names.append(file_name)
        if len(names) == 1:
            raise TikTokError("Duplicate material name.", code=40002)
        return real(self, adv, path, file_name)

    monkeypatch.setattr(TikTokAPI, "upload_image_file", picky)
    media = _real_image(store, tmp_path, "1.jpg", (640, 640))
    spec = _spec(carousel_media=[media])
    assert bulk.ensure_carousel_images(store, api, spec, HN) is None
    assert len(names) == 2 and names[0] != names[1]
    assert names[0].startswith("adflow-") and names[1].startswith(names[0].rsplit(".", 1)[0] + "-")
    assert spec["ad"]["image_ids"]
