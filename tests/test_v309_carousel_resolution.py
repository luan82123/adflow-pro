"""30/11/2026 (video khách, Live 3.0.8): tạo QC carousel lỗi
«Không tải được ảnh carousel lên tài khoản: Upload Error: Exceeds maximum image resolution.»

Ảnh chụp máy ảnh (vd 6000x4000) trước đây được gửi nguyên cỡ, hoặc đặt lên nền mờ vẫn giữ cỡ gốc
(7600x4000). TikTok chỉ nhận ảnh carousel 1200x628 / 640x640 / 720x1280 (Specifications for Carousel Ads),
nên ảnh gửi đi luôn đúng một trong ba cỡ đó.
"""

from pathlib import Path

import pytest
from PIL import Image

import imagefit

ALLOWED = {(1200, 628), (640, 640), (720, 1280)}


def _photo(tmp_path: Path, name: str, size, fmt="JPEG") -> str:
    path = tmp_path / name
    Image.new("RGB", size, (200, 120, 40)).save(path, fmt)
    return str(path)


def _size(path: str):
    with Image.open(path) as image:
        return image.size


@pytest.mark.parametrize(
    "size,want",
    [
        ((6000, 4000), (1200, 628)),  # ảnh máy ảnh ngang, sai tỉ lệ
        ((4000, 6000), (720, 1280)),  # ảnh máy ảnh dọc, sai tỉ lệ
        ((3000, 3000), (640, 640)),  # vuông, đúng tỉ lệ nhưng quá lớn
        ((2400, 1256), (1200, 628)),  # đúng tỉ lệ ngang nhưng gấp đôi cỡ
        ((1440, 2560), (720, 1280)),  # đúng tỉ lệ dọc nhưng gấp đôi cỡ
        ((500, 500), (640, 640)),  # nhỏ hơn chuẩn: giữ hành vi cũ (lên khung chuẩn)
    ],
)
def test_carousel_image_is_sent_at_a_tiktok_carousel_size(tmp_path, size, want):
    source = _photo(tmp_path, "MQ2A0016_1_.jpg", size)
    ready, note = imagefit.fit_for_carousel(source)
    assert _size(ready) == want
    assert note
    assert Path(source).exists() and _size(source) == size  # không sửa file gốc của khách


@pytest.mark.parametrize("size", sorted(ALLOWED))
def test_image_already_at_tiktok_size_is_sent_unchanged(tmp_path, size):
    source = _photo(tmp_path, "dung-chuan.jpg", size)
    ready, note = imagefit.fit_for_carousel(source)
    assert ready == source
    assert note == ""


def test_large_png_is_downscaled_too(tmp_path):
    source = _photo(tmp_path, "banner.png", (2560, 2560), "PNG")
    ready, _ = imagefit.fit_for_carousel(source)
    assert _size(ready) == (640, 640)
