"""File thật từ khách không được chặn nhầm (lỗi «tất cả khách không nhận video/ảnh»)."""

from pathlib import Path

import app

FIX = Path(__file__).parent / "fixtures" / "media"


def test_photoshop_jpeg_with_print_plist_is_accepted():
    # Photoshop ghi «<!DOCTYPE plist …>» trong APP13; trước đây bị coi là HTML.
    assert app._magic_ok("anh.jpg", (FIX / "photoshop_plist.jpg").read_bytes())


def test_phone_jpeg_with_trailing_data_is_accepted_but_trailing_html_is_not():
    blob = (FIX / "photoshop_plist.jpg").read_bytes()
    assert app._magic_ok("motion.jpg", blob + b"\x00\x00\x00\x18ftypmp42" + b"\x01" * 4096)
    assert not app._magic_ok("bad.jpg", blob + b"<script>alert(1)</script>")


def test_plist_with_script_is_still_blocked():
    blob = (FIX / "photoshop_plist.jpg").read_bytes()
    old = b"<key>com.apple.print.ticket.creator</key>"
    evil = blob.replace(old, b"<script>alert(1)</script>".ljust(len(old)), 1)  # giữ nguyên độ dài segment
    assert evil != blob
    assert not app._magic_ok("evil.jpg", evil)


def test_upload_limit_is_500mb(app):
    assert app.config["MAX_CONTENT_LENGTH"] == 500 * 1024 * 1024


def test_tiktok_upload_accepts_videos_over_50mb_and_rejects_over_500mb(tmp_path):
    """Lỗi thật (máy khách): «File creative vượt 50MB» khi lưu mẫu với video ~60MB."""
    import tiktok_api

    medium = tmp_path / "quay-dien-thoai.mp4"
    with open(medium, "wb") as fh:
        fh.seek(60 * 1024 * 1024 - 1)
        fh.write(b"\0")
    body = tiktok_api._encode_multipart("b", {"advertiser_id": "1"}, {"video_file": medium})
    assert len(body) > 60 * 1024 * 1024

    huge = tmp_path / "qua-lon.mp4"
    with open(huge, "wb") as fh:
        fh.seek(tiktok_api.MAX_CREATIVE_BYTES)
        fh.write(b"\0")
    try:
        tiktok_api._encode_multipart("b", {}, {"video_file": huge})
    except tiktok_api.TikTokError as exc:
        assert "500MB" in str(exc)
    else:
        raise AssertionError("file quá 500MB phải bị chặn trước khi đọc vào bộ nhớ")
