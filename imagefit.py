"""Chuẩn bị ảnh carousel theo kích thước TikTok nhận (ngang 1200x628, vuông 640x640, dọc 720x1280).

Lỗi thật (máy khách): «This image's ratio isn't supported» khi tạo quảng cáo, sau khi đã tạo chiến dịch và nhóm QC.
Ảnh sai tỉ lệ được đặt giữa một nền mờ của chính ảnh đó (không cắt mất nội dung), lưu thành file mới cạnh file gốc.
"""
from __future__ import annotations

import hashlib
import math
import os
import time
from pathlib import Path

# (rộng, cao, tên) theo trang Specifications for Carousel Ads của TikTok.
TARGETS = ((1200, 628, "ngang 1200x628"), (640, 640, "vuông 640x640"), (720, 1280, "dọc 720x1280"))
RATIO_TOLERANCE = 0.01  # lệch tỉ lệ tối đa 1%


class ImageFitError(Exception):
    pass


def _nearest(width: int, height: int):
    ratio = width / height
    return min(TARGETS, key=lambda t: abs(math.log(ratio / (t[0] / t[1]))))


def _ratio_ok(width: int, height: int, target) -> bool:
    want = target[0] / target[1]
    return abs((width / height) - want) / want <= RATIO_TOLERANCE


def fit_for_carousel(path: str) -> tuple[str, str]:
    """Trả (đường dẫn ảnh gửi TikTok, ghi chú). Ảnh đúng chuẩn thì trả nguyên file, ghi chú rỗng."""
    try:
        from PIL import Image, ImageFilter, ImageOps
    except ImportError:  # bản cũ thiếu Pillow: giữ hành vi cũ, để TikTok tự báo
        return path, ""
    source = Path(path)
    try:
        with Image.open(source) as opened:
            opened.load()
            fmt = opened.format
            image = ImageOps.exif_transpose(opened)
    except Exception:
        # Pillow không đọc được (định dạng lạ): gửi nguyên file, TikTok sẽ báo lỗi cụ thể nếu không nhận.
        return path, ""
    width, height = image.size
    if width < 1 or height < 1:
        raise ImageFitError(f"ảnh {source.name} không có kích thước.")
    target = _nearest(width, height)
    tw, th = target[0], target[1]
    # Chỉ gửi nguyên file khi đã ĐÚNG cỡ chuẩn. Lỗi thật 30/11 (Live 3.0.8): ảnh máy ảnh 6000x4000 gửi nguyên cỡ
    # (hoặc đặt lên nền mờ vẫn giữ cỡ gốc) bị TikTok từ chối «Exceeds maximum image resolution».
    exact = (width, height) == (tw, th)
    if exact and fmt in ("JPEG", "PNG") and source.suffix.lower() in (".jpg", ".jpeg", ".png"):
        return path, ""

    canvas_w, canvas_h = tw, th  # luôn đúng cỡ TikTok nhận cho carousel: 1200x628, 640x640 hoặc 720x1280
    out = source.with_name(f"{source.stem}.tiktok-{canvas_w}x{canvas_h}.jpg")
    if out.exists() and out.stat().st_mtime >= source.stat().st_mtime:
        return str(out), _note(source.name, width, height, target, canvas_w, canvas_h)

    rgb = image.convert("RGB")
    background = ImageOps.fit(rgb, (canvas_w, canvas_h), Image.LANCZOS).filter(
        ImageFilter.GaussianBlur(radius=max(canvas_w, canvas_h) // 30)
    )
    background = Image.blend(background, Image.new("RGB", background.size, (0, 0, 0)), 0.25)
    fitted = ImageOps.contain(rgb, (canvas_w, canvas_h), Image.LANCZOS)
    background.paste(fitted, ((canvas_w - fitted.width) // 2, (canvas_h - fitted.height) // 2))
    tmp = out.with_name(out.name + ".part")
    background.save(tmp, "JPEG", quality=92, optimize=True)
    os.replace(tmp, out)
    return str(out), _note(source.name, width, height, target, canvas_w, canvas_h)


def _note(name: str, width: int, height: int, target, canvas_w: int, canvas_h: int) -> str:
    if _ratio_ok(width, height, target):
        return (
            f"Ảnh {name} ({width}x{height}) không đúng cỡ TikTok nhận cho carousel; "
            f"AdFlow đã chuyển thành {canvas_w}x{canvas_h} ({target[2]})."
        )
    return (
        f"Ảnh {name} ({width}x{height}) không đúng tỉ lệ TikTok nhận cho carousel; "
        f"AdFlow đã đặt ảnh lên nền mờ thành {canvas_w}x{canvas_h} ({target[2]})."
    )


def upload_name(path: str, unique: bool = False) -> str:
    """Tên gửi TikTok theo nội dung file: cùng ảnh → cùng tên, ảnh khác → tên khác (tránh trùng tên với ảnh khác)."""
    file_path = Path(path)
    digest = hashlib.md5(file_path.read_bytes()).hexdigest()[:12]
    suffix = file_path.suffix.lower() or ".jpg"
    extra = f"-{int(time.time() * 1000)}" if unique else ""
    return f"adflow-{digest}{extra}{suffix}"


# ---- Chuẩn hoá ảnh tải lên --------------------------------------------------------------
# Lỗi thật: ảnh lưu từ Facebook/Zalo/web thường là WebP/PNG mang đuôi .jpg, hoặc đuôi .jfif/.webp.
# Trước đây AdFlow báo «không phải jpg hoặc png hợp lệ». Giờ tự chuyển sang JPG/PNG chuẩn (RGB) rồi mới kiểm tra.
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".jfif", ".webp", ".gif", ".bmp", ".heic", ".heif", ".avif")
IMAGE_ACCEPT = ",".join(IMAGE_EXTS)
_MAX_PIXELS = 60_000_000  # ~ 7750x7750; lớn hơn coi là ảnh hỏng/bom giải nén


def _is_heic(blob: bytes) -> bool:
    return blob[4:8] == b"ftyp" and blob[8:12] in (b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1", b"avif")


def normalize_upload(name: str, blob: bytes, force: bool = False) -> tuple[str, bytes]:
    """Trả (tên, dữ liệu) ảnh JPG/PNG chuẩn. Ảnh đã đúng chuẩn thì trả nguyên. Lỗi → ImageFitError (tiếng Việt)."""
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    ext = "." + ext.lower() if ext else ""
    if _is_heic(blob):
        raise ImageFitError(
            f"Ảnh {name} là ảnh HEIC của iPhone. Mở ảnh rồi lưu/xuất lại dạng JPG (hoặc chụp màn hình ảnh) rồi tải lên."
        )
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return name, blob
    import io

    try:
        with Image.open(io.BytesIO(blob)) as probe:
            real = (probe.format or "").upper()
            width, height = probe.size
            mode = probe.mode
    except Exception as exc:
        if ext in (".jpg", ".jpeg", ".png"):
            return name, blob  # để bước kiểm tra cấu trúc file cũ quyết định (giữ hành vi trước đây)
        raise ImageFitError(f"Ảnh {name} bị hỏng hoặc không phải ảnh (mở không được).") from exc
    if width * height > _MAX_PIXELS:
        raise ImageFitError(f"Ảnh {name} quá lớn ({width}x{height}). Thu nhỏ dưới 7000 điểm ảnh mỗi cạnh rồi tải lại.")
    if not force and real == "JPEG" and ext in (".jpg", ".jpeg") and mode in ("RGB", "L"):
        return name, blob
    if not force and real == "PNG" and ext == ".png":
        return name, blob
    try:
        with Image.open(io.BytesIO(blob)) as image:
            image.seek(0)  # GIF/WebP động: lấy khung đầu
            image = ImageOps.exif_transpose(image)
            has_alpha = image.mode in ("RGBA", "LA", "PA") or (image.mode == "P" and "transparency" in image.info)
            out = io.BytesIO()
            if has_alpha:
                image.convert("RGBA").save(out, "PNG", optimize=True)
                new_ext = ".png"
            else:
                image.convert("RGB").save(out, "JPEG", quality=92, optimize=True)
                new_ext = ".jpg"
    except Exception as exc:
        raise ImageFitError(f"Không chuyển được ảnh {name} sang JPG/PNG.") from exc
    return (stem or "anh") + new_ext, out.getvalue()
