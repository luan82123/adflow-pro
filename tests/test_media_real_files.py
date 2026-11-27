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
