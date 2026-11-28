"""V2: «Nhạc của tôi» cho quảng cáo ảnh — tải MP3 từ máy, app tải lên từng TKQC lúc tạo."""
import io
import re

import builder
import bulk
import mock_tiktok
from tests.test_ql28_carousel import HN, _spec, _store_api
from tiktok_api import TikTokAPI

MP3 = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\xff\xfb\x90\x00" + b"\x00" * 4000


def _music(store, tmp_path, blob=MP3):
    path = tmp_path / "nhac-cua-toi.mp3"
    path.write_bytes(blob)
    return str(store.add_media("nhac-cua-toi.mp3", len(blob), str(path), "", "music", "", "h-music"))


def test_spec_carries_uploaded_music_and_never_sends_the_marker(app, tmp_path):
    store, _api = _store_api(app)
    media = _music(store, tmp_path)
    spec = _spec(music_id="UPLOAD", music_media=media)
    assert spec["ad"]["music_id"] == builder.MUSIC_UPLOAD and spec["ad"]["music_media"] == media
    missing = _spec(music_id="UPLOAD")
    assert any("Nhạc của tôi" in e for e in builder.validate(missing))


def test_music_uploads_once_per_account_and_reuses(app, tmp_path, monkeypatch):
    store, api = _store_api(app)
    media = _music(store, tmp_path)
    calls = []
    real = TikTokAPI.upload_music

    def spy(self, adv, path, *a, **kw):
        calls.append(adv)
        return real(self, adv, path, *a, **kw)

    monkeypatch.setattr(TikTokAPI, "upload_music", spy)
    spec = _spec(music_id="UPLOAD", music_media=media)
    assert bulk.upload_carousel_music(store, api, spec, HN) is None
    first = spec["ad"]["music_id"]
    assert first.startswith("UMUSIC") and calls == [HN]
    again = _spec(music_id="UPLOAD", music_media=media)
    assert bulk.upload_carousel_music(store, api, again, HN) is None
    assert again["ad"]["music_id"] == first and calls == [HN], "chạy lại TK này không tải lần nữa"
    other = _spec(music_id="UPLOAD", music_media=media)
    assert bulk.upload_carousel_music(store, api, other, "7200000000000002003") is None
    assert calls == [HN, "7200000000000002003"], "TK khác phải tải riêng"
    assert mock_tiktok.STATE["music_uploads"][-1]["file_name"] == "nhac-cua-toi.mp3"
    # music_id thật được dùng trong payload, không còn «UPLOAD».
    built = builder.validate(spec)
    assert not any("Nhạc của tôi" in e for e in built)


def test_missing_music_file_stops_the_account(app, tmp_path):
    store, api = _store_api(app)
    media = _music(store, tmp_path)
    (tmp_path / "nhac-cua-toi.mp3").unlink()
    error = bulk.upload_carousel_music(store, api, _spec(music_id="UPLOAD", music_media=media), HN)
    assert error and "file nhạc" in error


def test_template_editor_accepts_mp3_and_rejects_other_files(client, app):
    page = client.get("/campaigns/new").get_data(as_text=True)
    assert 'value="UPLOAD"' in page and 'name="new_music"' in page
    token = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
    from tests.test_taothat_rc import _form

    form = dict(_form(ad_format="CAROUSEL_ADS", music_id="UPLOAD"))
    form["csrf"] = token
    bad = dict(form)
    bad["new_music"] = (io.BytesIO(b"RIFF....WAVEfmt "), "nhac.wav")
    text = client.post("/campaigns/new", data=bad, content_type="multipart/form-data").get_data(as_text=True)
    assert "chỉ nhận file MP3" in text
    fake = dict(form)
    fake["new_music"] = (io.BytesIO(b"<html>not mp3</html>"), "nhac.mp3")
    text = client.post("/campaigns/new", data=fake, content_type="multipart/form-data").get_data(as_text=True)
    assert "không phải file MP3" in text
    store = app.extensions["adflow"]["store"]
    good = dict(form)
    good["new_music"] = (io.BytesIO(MP3), "bai-hat.mp3")
    client.post("/campaigns/new", data=good, content_type="multipart/form-data")
    assert any(row["kind"] == "music" and row["filename"] == "bai-hat.mp3" for row in store.list_media())
