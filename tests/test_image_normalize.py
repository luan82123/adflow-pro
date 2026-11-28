"""Ảnh lưu từ Facebook/Zalo/web hay sai đuôi (WebP/PNG mang đuôi .jpg, .jfif). AdFlow tự chuyển thay vì báo lỗi."""
import io
import os

import pytest
from PIL import Image

import imagefit


def _img(fmt, mode="RGB", size=(320, 240)):
    buf = io.BytesIO()
    Image.frombytes(mode, size, os.urandom(size[0] * size[1] * len(mode))).save(buf, fmt)
    return buf.getvalue()


@pytest.mark.parametrize(
    "name,fmt,mode,want_ext",
    [
        ("a.jpg", "WEBP", "RGB", ".jpg"),
        ("a.jpg", "PNG", "RGB", ".jpg"),
        ("a.png", "JPEG", "RGB", ".jpg"),
        ("a.jfif", "JPEG", "RGB", ".jpg"),
        ("a.webp", "WEBP", "RGBA", ".png"),
        ("a.gif", "GIF", "RGB", ".jpg"),
        ("a.bmp", "BMP", "RGB", ".jpg"),
        ("a.jpg", "JPEG", "CMYK", ".jpg"),
    ],
)
def test_converts_to_clean_jpg_png(name, fmt, mode, want_ext):
    import app

    if fmt == "GIF":
        blob = _img("GIF", "RGB")
    else:
        blob = _img(fmt, mode)
    new_name, data, problem = app._normalize_image(name, blob)
    assert problem == ""
    assert new_name == "a" + want_ext
    with Image.open(io.BytesIO(data)) as im:
        assert im.format == ("PNG" if want_ext == ".png" else "JPEG")
        assert im.mode in ("RGB", "RGBA")


def test_clean_files_unchanged():
    import app

    for name, fmt in (("x.jpg", "JPEG"), ("x.png", "PNG")):
        blob = _img(fmt)
        assert app._normalize_image(name, blob) == (name, blob, "")


def test_heic_and_garbage_have_vietnamese_reason():
    import app

    heic = b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64
    assert "HEIC" in app._normalize_image("iphone.jpg", heic)[2]
    assert "hỏng" in app._normalize_image("x.webp", b"not an image at all")[2]
    assert app._normalize_image("x.jpg", b"not an image at all")[2]  # vẫn bị chặn ở bước kiểm tra cấu trúc
    assert app._normalize_image("x.txt", b"abc")[2]


def test_html_rejected_or_stripped():
    import app

    blob = _img("PNG") + b"<script>alert(1)</script>"
    for name in ("x.png", "x.jpg"):
        # V2: ảnh thật kèm phần lạ được vẽ lại từ điểm ảnh, phần lạ bị bỏ (không còn từ chối nhầm ảnh thật).
        new_name, data, problem = app._normalize_image(name, blob)
        assert problem == "" and b"<script" not in data
        assert app._magic_ok(new_name, data)
    # Không phải ảnh (HTML đội lốt .png) vẫn bị chặn.
    assert app._normalize_image("x.png", b"<html><script>alert(1)</script></html>")[2]


def test_png_with_editor_metadata_is_accepted():
    """Lỗi thật V1 28/11: «Ảnh 20261125-180343.png có nội dung lạ trong file nên AdFlow không nhận»."""
    import app
    from PIL import PngImagePlugin

    info = PngImagePlugin.PngInfo()
    info.add_itxt("XML:com.adobe.xmp", '<?xpacket begin=""?><x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF><rdf:Description><a href="https://canva.com" onclick="x()">Canva</a></rdf:Description></rdf:RDF></x:xmpmeta>')
    buf = io.BytesIO()
    Image.frombytes("RGB", (300, 200), os.urandom(300 * 200 * 3)).save(buf, "PNG", pnginfo=info)
    name, data, problem = app._normalize_image("20261125-180343.png", buf.getvalue())
    assert problem == "", problem
    assert app._magic_ok(name, data)
