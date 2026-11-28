"""Hàng đợi tạo chiến dịch. JobManager._run_job chạy từng tài khoản; ItemRunner.call là một lần dry-run hoặc tạo thật."""

from __future__ import annotations

import contextvars
import copy
from contextlib import nullcontext
import hashlib
import json
import logging
import math
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

_LAUNCH = contextvars.ContextVar("adflow_launch_scope", default=None)

import builder
import imagefit
from appconfig import effective_mode, env, note_number, safety_wait
from tiktok_api import (
    TikTokAPI,
    TikTokError,
    TikTokPartial,
    file_upload_id,
    is_duplicate_material_name,
    late_margin,
    operation_status_of,
    recent_status,
    request_timeout,
    status_confirmed,
)


_claim_owner: contextvars.ContextVar[tuple[str, int]] = contextvars.ContextVar("adflow_claim_owner", default=("", 0))
_defer_enable: contextvars.ContextVar[bool] = contextvars.ContextVar("adflow_defer_enable", default=False)


def is_smart_plus_campaign(row: dict | None, mode: str = "") -> bool:
    """Smart+ trên API thật là campaign_automation_type, không phải trường mock smart_plus."""
    if mode == "smart_plus":
        return True
    row = row or {}
    if str(row.get("campaign_automation_type") or "") == "UPGRADED_SMART_PLUS":
        return True
    return bool(row.get("smart_plus"))


class HaltedLaunch(Exception):
    """Dừng khẩn cấp hoặc huỷ lượt. Không gửi create."""

    def __init__(self, warnings: list[str] | None = None):
        super().__init__("halted")
        self.warnings = list(warnings or [])


class ReconcileError(Exception):
    """Đối soát không chắc chắn. Không được tạo thêm object."""

    def __init__(self, message: str, *, duplicate: bool = False, ids: list | None = None):
        super().__init__(message)
        self.duplicate = duplicate
        self.ids = list(ids or [])


def _force_disable(bodies: dict) -> None:
    """Mọi create sau stopall phải DISABLE, kể cả khi request vẫn được gửi."""
    for key in ("campaign", "adgroup", "ad"):
        body = bodies.get(key)
        if not isinstance(body, dict):
            continue
        if "operation_status" in body:
            body["operation_status"] = "DISABLE"
        creatives = body.get("creatives")
        if isinstance(creatives, list):
            for creative in creatives:
                if isinstance(creative, dict) and "operation_status" in creative:
                    creative["operation_status"] = "DISABLE"


def object_marker(version: str, advertiser_id: str, index, level: str) -> str:
    raw = f"{version}:{advertiser_id}:{index}:{level}"
    return hashlib.sha256(raw.encode()).hexdigest()[:8]


def stamped_name(name: str, marker: str) -> str:
    suffix = f" #{marker}"
    text = str(name or "")
    if text.endswith(suffix):
        return text
    return builder.truncate_name(text, builder.NAME_LIMIT - builder.name_weight(suffix)) + suffix


def _stamp_bodies(bodies: dict, version: str, advertiser_id: str, index) -> dict:
    """Gắn dấu riêng vào tên campaign, adgroup và ad để chỉ nhận đúng object của lượt này."""
    if not version:
        return bodies
    advertiser_id = str(advertiser_id or "")
    campaign = bodies.get("campaign") or {}
    if campaign.get("campaign_name"):
        campaign["campaign_name"] = stamped_name(campaign["campaign_name"], object_marker(version, advertiser_id, index, "campaign"))
    adgroup = bodies.get("adgroup") or {}
    if adgroup.get("adgroup_name"):
        adgroup["adgroup_name"] = stamped_name(adgroup["adgroup_name"], object_marker(version, advertiser_id, index, "adgroup"))
    ad = bodies.get("ad") or {}
    base = ad.get("ad_name") or ""
    creatives = ad.get("creatives") or []
    if not base and creatives:
        base = creatives[0].get("ad_name") or ""
    if base:
        stamped = stamped_name(base, object_marker(version, advertiser_id, index, "ad"))
        ad["ad_name"] = stamped
        for creative in creatives:
            if "ad_name" in creative:
                creative["ad_name"] = stamped
    return bodies


def _created_timestamp(raw) -> float | None:
    """TikTok v1.3 trả 'YYYY-MM-DD HH:MM:SS' (UTC). Mock cũ có thể trả epoch."""
    if raw is None or raw is False or raw == "":
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    text = str(raw).strip()
    try:
        return float(text)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        return parsed.replace(tzinfo=timezone.utc).timestamp()
    return None


def _op(row: dict) -> str:
    """Trạng thái nhìn thấy, kể cả khi get còn chậm sau DELETE hoặc status/update."""
    return operation_status_of(row or {})


def _deleted(row: dict) -> bool:
    operation = _op(row)
    secondary = str(row.get("secondary_status") or "").upper()
    return operation in {"DELETE", "DELETED"} or "DELETE" in secondary


def _pick(rows: list, name_key: str, name: str, parent_id: str, parent_key: str = "") -> dict | None:
    """Khớp đúng dấu. Bỏ object đã xoá. create_time không đọc được thì dừng, không tạo mới."""
    matches = []
    unreadable = []
    for row in rows:
        if str(row.get(name_key) or "") != name or not name:
            continue
        if parent_key and str(row.get(parent_key) or "") != parent_id:
            continue
        if _deleted(row):
            continue
        if _created_timestamp(row.get("create_time")) is None:
            unreadable.append(row)
            continue
        matches.append(row)
    if unreadable and not matches:
        ident = unreadable[0].get("campaign_id") or unreadable[0].get("adgroup_id") or unreadable[0].get("ad_id") or "?"
        raise ReconcileError(f"create_time không đọc được ({ident}).")
    if not matches:
        return None
    if len(matches) > 1:
        ids = [str(row.get("campaign_id") or row.get("adgroup_id") or row.get("ad_id") or "") for row in matches]
        raise ReconcileError(
            "Nhiều object trùng dấu: " + ", ".join(ids) + ". Xoá hoặc đổi tên bớt trên TikTok, rồi quản trị chọn đúng ID. Chưa tạo thêm.",
            duplicate=True,
            ids=ids,
        )
    return matches[0]


def _seconds_until(stamp: str) -> float | None:
    age = _claim_age_seconds({"updated_at": stamp})
    if age is None:
        return None
    return -age


def _claim_age_seconds(claim: dict) -> float | None:
    text = str(claim.get("updated_at") or "")
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            started = datetime.strptime(text, fmt)
        except ValueError:
            continue
        return (datetime.now() - started).total_seconds()
    return None


def _bounded_env(name: str, default: float, low: float, high: float) -> float:
    raw = (env(name, "") or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        note_number(name, f"Bỏ qua {name} không hợp lệ, dùng {default:g}.")
        return default
    if not math.isfinite(value) or value <= 0:
        note_number(name, f"Bỏ qua {name} không hợp lệ, dùng {default:g}.")
        return default
    bounded = min(high, max(low, value))
    if bounded != value:
        note_number(name, f"Chỉnh {name} về {bounded:g}.")
    return bounded


def _late_window() -> float:
    return _bounded_env("ADFLOW_LATE_RECONCILE_FOR", 1800.0, 1.0, 7200.0)


def _late_tail() -> float:
    return _bounded_env("ADFLOW_LATE_TAIL_FOR", 86400.0, 1.0, 86400.0)


def _row_age_seconds(row: dict) -> float:
    text = str(row.get("opened_at") or "")
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            opened = datetime.strptime(text, fmt)
        except ValueError:
            continue
        return max(0.0, (datetime.now() - opened).total_seconds())
    return 0.0


def _sweep_delay(row: dict | None) -> float:
    """Cửa sổ dày không giãn quá 60 giây trong 2 giờ đầu. Đuôi: 5 phút đến mốc 2 giờ, rồi mỗi giờ."""
    raw = env("ADFLOW_LATE_SWEEP_INTERVAL", "")
    if raw not in ("", None):
        return _bounded_env("ADFLOW_LATE_SWEEP_INTERVAL", 1.0, 0.05, 300.0)
    row = row or {}
    age = _row_age_seconds(row)
    if (row.get("phase") or "dense") == "tail":
        return 300.0 if age < 7200 else 3600.0
    ticks = int(row.get("ticks") or 0)
    if ticks < 3:
        return 1.0
    if ticks < 15:
        return 5.0
    if ticks < 30:
        return 30.0
    return 60.0


def _error_delay(fails: int) -> float:
    """Nhịp riêng khi GET lỗi. Không dùng ticks, để sự cố TikTok không bị gọi mỗi giây."""
    if fails <= 1:
        return 5.0
    if fails == 2:
        return 30.0
    return 60.0


def _levels_complete(created: dict | None) -> bool:
    created = created or {}
    return bool(created.get("campaign_id") and created.get("adgroup_id") and (created.get("ad_ids") or []))


def _real_id(value) -> str:
    text = str(value or "").strip()
    if text.lower() in ("", "none", "null"):
        return ""
    return text


def _unowned_message(reported: dict | None, kept: dict | None) -> str:
    """Chỉ khi create trả về một id thật rồi đối soát không thấy id đó thuộc tài khoản."""
    reported = reported or {}
    kept = kept or {}
    lost: list[str] = []
    for key in ("campaign_id", "adgroup_id"):
        before = _real_id(reported.get(key))
        if before and before != _real_id(kept.get(key)):
            lost.append(before)
    kept_ads = {_real_id(item) for item in kept.get("ad_ids") or []}
    for ad_id in reported.get("ad_ids") or []:
        before = _real_id(ad_id)
        if before and before not in kept_ads:
            lost.append(before)
    if not lost:
        return ""
    return "ID không thuộc tài khoản này. Chưa khoá tài khoản."


def _merge_created(left: dict | None, right: dict | None) -> dict:
    left = left or {}
    right = right or {}
    ads = list(left.get("ad_ids") or right.get("ad_ids") or [])
    return {
        "campaign_id": str(left.get("campaign_id") or right.get("campaign_id") or ""),
        "adgroup_id": str(left.get("adgroup_id") or right.get("adgroup_id") or ""),
        "ad_ids": ads,
    }


def _reconcile_message(exc: Exception) -> str:
    if isinstance(exc, ReconcileError) and exc.duplicate:
        return _redact_token(str(exc), "")
    return _redact_token(f"Không đối soát được với TikTok ({exc}). Chưa tạo thêm. Hãy thử lại sau.", "")


_media_locks: dict[tuple[int, str], threading.Lock] = {}
_media_locks_guard = threading.Lock()


def _media_advertiser_lock(media_id: int, advertiser_id: str) -> threading.Lock:
    key = (int(media_id), str(advertiser_id))
    with _media_locks_guard:
        lock = _media_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _media_locks[key] = lock
        return lock


def ensure_account_video(store, api: TikTokAPI, spec: dict, advertiser_id: str) -> str | None:
    """Tải hoặc bind video cho đúng advertiser trước khi tạo campaign. Trả về lỗi nếu không làm được."""
    ad = spec.setdefault("ad", {})
    media_id = str(ad.get("media_id") or "")
    if not media_id.isdigit():
        return _bind_raw_video(store, api, ad, advertiser_id)
    with _media_advertiser_lock(int(media_id), advertiser_id):
        cached = store.get_media_video(int(media_id), advertiser_id)
        if cached:
            ad["video_id"] = cached
            return None
        row = store.get_media(int(media_id))
        if not row:
            return "Không tìm thấy video trong thư viện."
        path = str(row.get("path") or "")
        source = str(row.get("video_id") or "")
        try:
            if path and os.path.isfile(path):
                data = api.upload_video(advertiser_id, path)
            elif source:
                data = api.upload_video_by_id(advertiser_id, source)
            else:
                return f"Không có file video để tải lên tài khoản {advertiser_id}."
        except TikTokError as exc:
            return _redact_token(f"Không tải được video lên tài khoản {advertiser_id}: {exc}", api.access_token)
        try:
            video_id = file_upload_id(data, "video_id")
        except TikTokError as exc:
            return _redact_token(f"Không tải được video lên tài khoản {advertiser_id}: {exc}", api.access_token)
        store.save_media_video(int(media_id), advertiser_id, video_id)
        ad["video_id"] = video_id
        return None


def _cover_url(info) -> str:
    rows = []
    if isinstance(info, dict):
        rows = list(info.get("list") or [])
        if not rows and (info.get("video_cover_url") or info.get("poster_url")):
            rows = [info]
    elif isinstance(info, list):
        rows = info
    for row in rows:
        if not isinstance(row, dict):
            continue
        for key in ("video_cover_url", "poster_url"):
            if str(row.get(key) or "").strip():
                return str(row[key]).strip()
    return ""


def _cover_mode(api) -> str:
    """Chế độ đang chạy trên client, không phải biến môi trường lúc khởi động."""
    from appconfig import normalize_mode

    return normalize_mode(getattr(api, "mode", "") or "", "mock")


def _cover_cache_key(api, base: str) -> str:
    return f"{_cover_mode(api)}:{base}"


def _redact_token(text: str, token: str) -> str:
    from redact import redact

    return redact(text, token)


def _attempt_note(api, label: str, exc: TikTokError | None = None) -> str:
    if exc is None:
        code = 0
        rid = getattr(api, "last_request_id", "") or ""
    else:
        code = "" if exc.code is None else exc.code
        rid = exc.request_id or getattr(api, "last_request_id", "") or ""
    text = f"{label} code {code}"
    if rid:
        text += f" request_id {rid}"
    return _redact_token(text, getattr(api, "access_token", "") or "")


def _material_binding_message(exc: TikTokError) -> str:
    if str(exc.code) != "51004":
        return ""
    text = str(exc).lower()
    if "checkmaterialbinding" in text or "authorization_deny" in text or "error_code=1601" in text:
        return "Video hoặc ảnh bìa chưa gắn với tài khoản này, hoặc thiếu ảnh bìa. TikTok từ chối tạo quảng cáo."
    return ""


def _cover_warn(spec: dict, text: str) -> None:
    notes = spec.setdefault("_warnings", [])
    if text not in notes:
        notes.append(text)


def _remember_cover(store, cache_key: str, advertiser_id: str, image_id: str, ad: dict) -> None:
    ad["image_id"] = image_id
    if store and cache_key and image_id:
        store.save_media_cover(cache_key, advertiser_id, image_id)


def _suggest_frame(api: TikTokAPI, advertiser_id: str, video_id: str) -> tuple[str, str]:
    frames = api.video_suggestcover(advertiser_id, video_id, 1)
    rows = []
    if isinstance(frames, dict):
        rows = list(frames.get("list") or [])
    elif isinstance(frames, list):
        rows = frames
    row = rows[0] if rows and isinstance(rows[0], dict) else {}
    return str(row.get("id") or "").strip(), str(row.get("url") or "").strip()


def _upload_local_cover(api: TikTokAPI, spec: dict, advertiser_id: str, path: str, log: bool, file_name: str | None = None) -> str:
    """UPLOAD_BY_FILE trước. 51004 thì /file/temporarily/upload/ rồi UPLOAD_BY_FILE_ID, cùng host."""
    try:
        uploaded = api.upload_image_file(advertiser_id, path, file_name) if file_name else api.upload_image_file(advertiser_id, path)
    except TikTokError as exc:
        _cover_warn(spec, _attempt_note(api, "UPLOAD_BY_FILE /file/image/ad/upload/", exc))
        if str(exc.code) != "51004":
            raise
    else:
        if log:
            _cover_warn(spec, _attempt_note(api, "UPLOAD_BY_FILE /file/image/ad/upload/"))
        return file_upload_id(uploaded, "image_id")
    try:
        staged = api.upload_temporary(advertiser_id, path, "image", file_name) if file_name else api.upload_temporary(advertiser_id, path, "image")
        if log:
            _cover_warn(spec, _attempt_note(api, "FILE /file/temporarily/upload/"))
        file_id = file_upload_id(staged, "file_id")
    except TikTokError as exc:
        _cover_warn(spec, _attempt_note(api, "FILE /file/temporarily/upload/", exc))
        raise
    try:
        uploaded = api.upload_image_by_file_id(advertiser_id, file_id, file_name or os.path.basename(path))
    except TikTokError as exc:
        _cover_warn(spec, _attempt_note(api, "UPLOAD_BY_FILE_ID /file/image/ad/upload/", exc))
        raise
    if log:
        _cover_warn(spec, _attempt_note(api, "UPLOAD_BY_FILE_ID /file/image/ad/upload/"))
    return file_upload_id(uploaded, "image_id")


def ensure_carousel_images(store, api: TikTokAPI, spec: dict, advertiser_id: str) -> str | None:
    """QL-28 B: ảnh carousel phải là image_id của ĐÚNG tài khoản. Tải từng ảnh thư viện lên TK, nhớ theo TK.

    Lỗi một ảnh thì dừng tài khoản đó (không tạo carousel thiếu ảnh). Trả câu lỗi hoặc None.
    """
    ad = spec.setdefault("ad", {})
    if str(ad.get("ad_format") or "") != "CAROUSEL_ADS":
        return None
    media = [str(item) for item in (ad.get("carousel_media") or []) if str(item).strip()]
    if not media:
        return None if ad.get("image_ids") else "Quảng cáo carousel chưa có ảnh."
    found: list[str] = []
    for media_id in media:
        if not media_id.isdigit():
            return f"Ảnh carousel {media_id} không có trong thư viện."
        cache_key = _cover_cache_key(api, f"carousel:{media_id}")
        cached = store.get_media_cover(cache_key, advertiser_id)
        if cached:
            found.append(cached)
            continue
        row = store.get_media(int(media_id))
        path = str((row or {}).get("path") or "")
        if not row or not path or not os.path.exists(path):
            return f"Không thấy file ảnh carousel #{media_id} trên máy."
        try:
            ready, note = imagefit.fit_for_carousel(path)
        except imagefit.ImageFitError as exc:
            return f"Ảnh carousel #{media_id}: {exc}"
        if note:
            _cover_warn(spec, note)
        name = imagefit.upload_name(ready)
        try:
            try:
                image_id = _upload_local_cover(api, spec, advertiser_id, ready, False, name)
            except TikTokError as exc:
                if not is_duplicate_material_name(exc):
                    raise
                # Tên đã có trong thư viện TKQC (thường do lần chạy trước/máy khác). Tải lại với tên mới.
                image_id = _upload_local_cover(api, spec, advertiser_id, ready, False, imagefit.upload_name(ready, unique=True))
        except TikTokError as exc:
            return f"Không tải được ảnh carousel lên tài khoản: {_redact_token(str(exc), '')}"
        store.save_media_cover(cache_key, advertiser_id, image_id)
        found.append(image_id)
    ad["image_ids"] = found
    return None


_log = logging.getLogger("adflow.bulk")
SUBMISSION_RETRY_WAITS = (5.0, 15.0)


def _log_create_failure(method_name: str, body: dict, exc: Exception) -> None:
    """Ghi đủ mã lỗi, request_id và nội dung đã gửi để «Gửi báo lỗi» tìm được nguyên nhân (TikTok hay chỉ báo chung chung)."""
    try:
        shown = json.dumps(body, ensure_ascii=False, default=str)
    except Exception:
        shown = str(body)
    _log.warning(
        "TikTok từ chối %s: code=%s request_id=%s message=%s body=%s",
        method_name, getattr(exc, "code", ""), getattr(exc, "request_id", ""), str(exc)[:300], shown[:4000],
    )


def submission_failed_hint(api, body: dict) -> str:
    """Sau khi thử lại vẫn «Submission failed»: đọc lại kênh TikTok của TKQC để nói rõ nguyên nhân thường gặp."""
    creative = ((body.get("creatives") or [{}])[0]) if isinstance(body, dict) else {}
    adv = str((body or {}).get("advertiser_id") or "")
    ident = str(creative.get("identity_id") or "")
    base = "TikTok từ chối tạo quảng cáo («Submission failed. Try again.»)."
    try:
        rows = (api.identity_get(adv) or {}).get("identity_list") or []
    except Exception:
        rows = []
    row = next((r for r in rows if isinstance(r, dict) and str(r.get("identity_id")) == ident), None)
    if row is not None:
        problem = builder.identity_problem(row)
        if problem:
            return f"{base} {problem}"
    return (f"{base} Thường do kênh TikTok «{creative.get('display_name') or ident or '?'}» chưa được cấp quyền đăng bài quảng cáo "
            "cho TKQC này, hoặc ảnh/video/nhạc chưa duyệt xong. Thử chọn kênh khác ở cột «Tài khoản TikTok» rồi chạy lại.")


def _fallback_music(api, body: dict) -> str:
    """Nhạc TikTok gợi ý theo chính các ảnh carousel (khác nhạc đang gửi). Rỗng khi không phải carousel có nhạc."""
    creative = ((body.get("creatives") or [{}])[0]) if isinstance(body, dict) else {}
    current = str(creative.get("music_id") or "")
    images = [str(x) for x in (creative.get("image_ids") or []) if str(x).strip()]
    if not current or not images:
        return ""
    probe = {"ad": {"ad_format": "CAROUSEL_ADS", "image_ids": images, "music_id": ""}}
    try:
        if ensure_carousel_music(api, probe, str(body.get("advertiser_id") or "")):
            return ""
    except Exception:
        return ""
    picked = str(probe["ad"].get("music_id") or "")
    return picked if picked and picked != current else ""


def _fallback_identity(api, body: dict) -> dict | None:
    """Kênh khác của TKQC còn đăng được bài (ưu tiên kênh BC), khác kênh đang gửi."""
    creative = ((body.get("creatives") or [{}])[0]) if isinstance(body, dict) else {}
    current = str(creative.get("identity_id") or "")
    adv = str((body or {}).get("advertiser_id") or "")
    try:
        rows = (api.identity_get(adv) or {}).get("identity_list") or []
    except Exception:
        return None
    usable = [r for r in rows if isinstance(r, dict) and str(r.get("identity_id") or "") and str(r.get("identity_id")) != current
              and str(r.get("identity_type") or "") in builder.PUSH_IDENTITY_TYPES and not builder.identity_problem(r)]
    usable.sort(key=lambda r: 0 if str(r.get("identity_type")) == "BC_AUTH_TT" else 1)
    if not usable:
        return None
    row = usable[0]
    return {"identity_id": str(row["identity_id"]), "identity_type": str(row.get("identity_type") or ""),
            "identity_authorized_bc_id": str(row.get("identity_authorized_bc_id") or ""), "display_name": row.get("display_name") or ""}


def is_submission_failed(exc: Exception) -> bool:
    text = str(exc).lower()
    return "submission failed" in text and "try again" in text


AUTO_MUSIC_KEYWORDS = ("background music", "upbeat")


MUSIC_MAX_BYTES = 10 * 1024 * 1024


def upload_carousel_music(store, api: TikTokAPI, spec: dict, advertiser_id: str) -> str | None:
    """«Nhạc của tôi»: tải file MP3 của mẫu lên ĐÚNG TK này (music_id nhạc tự tải chỉ thuộc một TK).

    Nhớ music_id theo (TK, md5 file) để chạy lại không tải lần nữa. Trả câu lỗi hoặc None.
    """
    ad = spec.setdefault("ad", {})
    media_id = str(ad.get("music_media") or "").strip()
    if not media_id:
        return "Mẫu chọn «Nhạc của tôi» nhưng chưa có file nhạc MP3."
    media = store.get_media(int(media_id)) if media_id.isdigit() else None
    path = Path(str((media or {}).get("path") or ""))
    if not media or not path.is_file():
        return "Không tìm thấy file nhạc của mẫu trên máy. Mở mẫu, tải lại file MP3 rồi lưu."
    digest = hashlib.md5(path.read_bytes()).hexdigest()
    key = f"music_upload:{advertiser_id}:{digest}"
    cached = str(store.get_setting(key) or "").strip()
    if cached:
        ad["music_id"] = cached
        return None
    try:
        data = api.upload_music(advertiser_id, str(path), file_name=str(media.get("filename") or path.name))
    except TikTokError as exc:
        return f"TikTok không nhận file nhạc: {_redact_token(str(exc), '')}"
    music_id = str((data or {}).get("music_id") or "").strip()
    if not music_id:
        return "TikTok không trả music_id sau khi tải nhạc."
    store.set_setting(key, music_id)
    ad["music_id"] = music_id
    return None


def ensure_carousel_music(api: TikTokAPI, spec: dict, advertiser_id: str) -> str | None:
    """QL-28 B: TikTok bắt buộc nhạc cho carousel. Nhạc trống hoặc AUTO → lấy nhạc TikTok gợi ý theo chính các ảnh
    đã tải lên tài khoản (SEARCH_BY_RECOMMEND cần image_urls). Không lấy được thì dừng tài khoản, không tạo QC câm.
    Gọi SAU ensure_carousel_images. Trả câu lỗi hoặc None.
    """
    import builder

    ad = spec.setdefault("ad", {})
    if str(ad.get("ad_format") or "") != "CAROUSEL_ADS":
        return None
    current = str(ad.get("music_id") or "").strip()
    if current and current != builder.MUSIC_AUTO:
        return None
    image_ids = [str(x) for x in (ad.get("image_ids") or []) if str(x).strip()]
    if not image_ids:
        return "Chưa có ảnh carousel nên không gợi ý được nhạc."
    try:
        info = api.image_info(advertiser_id, image_ids) or {}
        urls = [str(row.get("image_url") or "") for row in (info.get("list") or []) if row.get("image_url")]
        if not urls:
            return "Không đọc được link ảnh carousel để TikTok gợi ý nhạc. Hãy chọn nhạc cụ thể."
    except TikTokError as exc:
        return f"Không đọc được ảnh carousel để gợi ý nhạc: {_redact_token(str(exc), '')}. Hãy chọn nhạc cụ thể."
    # Gợi ý theo ảnh cần 2–35 link; carousel 1 ảnh (Ads Manager cho phép) thì gửi lặp link đó.
    rec_urls = (urls * 2)[:2] if len(urls) == 1 else urls[:35]
    # Tài khoản mới thường không có nhạc đã thích/gần đây và gợi ý theo ảnh có thể rỗng → cuối cùng lấy
    # bài đầu tiên của thư viện nhạc thương mại theo từ khoá trung tính (nhạc hệ thống, dùng được mọi TK).
    attempts = [("SEARCH_BY_RECOMMEND", {"image_urls": rec_urls}), ("SEARCH_BY_LIKED", {}), ("SEARCH_BY_HISTORY", {})]
    attempts += [("SEARCH_BY_KEYWORD", {"keyword": kw}) for kw in AUTO_MUSIC_KEYWORDS]
    last_error = ""
    for search_type, extra in attempts:
        try:
            data = api.music_list(advertiser_id, search_type, **extra) or {}
        except TikTokError as exc:
            last_error = _redact_token(str(exc), "")
            continue
        for row in data.get("musics") or data.get("list") or []:
            music_id = str(row.get("music_id") or "").strip()
            if music_id:
                ad["music_id"] = music_id
                return None
    if last_error:
        return f"Không lấy được nhạc tự động: {last_error}. Hãy chọn nhạc cụ thể."
    return "TikTok không gợi ý được nhạc cho bộ ảnh này. Hãy tìm và chọn nhạc cụ thể."


def ensure_video_cover(store, api: TikTokAPI, spec: dict, advertiser_id: str) -> str | None:
    """SINGLE_VIDEO cần image_ids khi TikTok đòi. Lỗi bìa không huỷ job: thử khung gợi ý, không có thì bỏ image_ids."""
    ad = spec.setdefault("ad", {})
    if str(ad.get("ad_format") or "SINGLE_VIDEO") != "SINGLE_VIDEO":
        return None
    if str(ad.get("image_id") or "").strip():
        return None
    sandbox = _cover_mode(api) == "sandbox"
    cover_media = str(ad.get("cover_media") or "").strip()
    if cover_media.isdigit() and store:
        cache_key = _cover_cache_key(api, f"cover:{cover_media}")
        cached = store.get_media_cover(cache_key, advertiser_id)
        if cached:
            ad["image_id"] = cached
            return None
        row = store.get_media(int(cover_media))
        path = str((row or {}).get("path") or "")
        if path and os.path.isfile(path):
            try:
                image_id = _upload_local_cover(api, spec, advertiser_id, path, sandbox)
                _remember_cover(store, cache_key, advertiser_id, image_id, ad)
                return None
            except TikTokError as exc:
                if not sandbox:
                    _cover_warn(spec, _redact_token(f"Không tải được ảnh bìa đã chọn: {exc}", api.access_token))
    if sandbox:
        known_url = str(ad.get("poster_url") or ad.get("video_cover_url") or "").strip()
        if known_url:
            try:
                uploaded = api.upload_image_by_url(advertiser_id, known_url)
                _cover_warn(spec, _attempt_note(api, "UPLOAD_BY_URL /file/image/ad/upload/"))
                media_id = str(ad.get("media_id") or "")
                video_id = str(ad.get("video_id") or "").strip()
                base = f"media:{media_id}" if media_id.isdigit() else f"video:{video_id or 'url'}"
                _remember_cover(store, _cover_cache_key(api, base), advertiser_id, file_upload_id(uploaded, "image_id"), ad)
                return None
            except TikTokError as exc:
                _cover_warn(spec, _attempt_note(api, "UPLOAD_BY_URL /file/image/ad/upload/", exc))
        _cover_warn(spec, "Sandbox không trả ảnh bìa của video. Hãy chọn ảnh bìa. Tạo tiếp không gửi image_ids.")
        return None
    video_id = str(ad.get("video_id") or "").strip()
    if not video_id:
        _cover_warn(spec, "Thiếu video nên không lấy được ảnh bìa. Tạo tiếp không gửi image_ids.")
        return None
    media_id = str(ad.get("media_id") or "")
    cache_key = _cover_cache_key(api, f"media:{media_id}" if media_id.isdigit() else f"video:{video_id}")
    if store:
        cached = store.get_media_cover(cache_key, advertiser_id)
        if cached:
            ad["image_id"] = cached
            return None
    cover = ""
    try:
        cover = _cover_url(api.video_info(advertiser_id, video_id))
    except TikTokError:
        cover = ""
    if not cover:
        try:
            cover = _cover_url(api.video_search(advertiser_id, video_id))
        except TikTokError:
            cover = ""
    if cover:
        try:
            uploaded = api.upload_image_by_url(advertiser_id, cover)
            _remember_cover(store, cache_key, advertiser_id, file_upload_id(uploaded, "image_id"), ad)
            return None
        except TikTokError as exc:
            _cover_warn(spec, _redact_token(f"Không tải được ảnh bìa lên TikTok: {exc}", api.access_token))
    frame_id = ""
    frame_url = ""
    try:
        frame_id, frame_url = _suggest_frame(api, advertiser_id, video_id)
    except TikTokError:
        frame_id = ""
    if frame_url:
        try:
            uploaded = api.upload_image_by_url(advertiser_id, frame_url)
            _remember_cover(store, cache_key, advertiser_id, file_upload_id(uploaded, "image_id"), ad)
            _cover_warn(spec, "Không dùng được ảnh bìa gốc. Đã tải khung hình gợi ý.")
            return None
        except TikTokError:
            frame_url = ""
    if frame_id:
        _remember_cover(store, cache_key, advertiser_id, frame_id, ad)
        _cover_warn(spec, "Không tải được ảnh bìa lên TikTok. Dùng khung hình gợi ý.")
        return None
    _cover_warn(spec, "Không lấy được ảnh bìa. Tạo tiếp không gửi image_ids.")
    return None


def _video_already_owned(info: dict | None, source: str) -> bool:
    if not info:
        return False
    if str(info.get("video_id") or "") == source:
        return True
    for row in info.get("list") or []:
        if str(row.get("video_id") or "") == source:
            return True
    return False


def preview_account_video(store, api: TikTokAPI, spec: dict, advertiser_id: str) -> str | None:
    """Dry run chỉ đọc. Không upload và không bind."""
    ad = spec.setdefault("ad", {})
    media_id = str(ad.get("media_id") or "")
    if media_id.isdigit():
        row = store.get_media(int(media_id))
        if not row:
            return "Không tìm thấy video trong thư viện."
        if not (row.get("path") or row.get("video_id")):
            return f"Không có file video để tải lên tài khoản {advertiser_id}."
        return None
    source = str(ad.get("video_id") or "")
    if not source or store.get_video_binding(source, advertiser_id):
        return None
    try:
        info = api.video_info(advertiser_id, source)
    except TikTokError as exc:
        message = str(exc)
        if "does not exist in advertiser" in message:
            return None
        return _redact_token(f"Không gắn được video {source} cho tài khoản {advertiser_id}: {exc}", api.access_token)
    if _video_already_owned(info, source):
        return None
    return None


def _bind_raw_video(store, api: TikTokAPI, ad: dict, advertiser_id: str) -> str | None:
    """video_id không có trong thư viện vẫn phải được gắn cho từng tài khoản trước khi tạo campaign."""
    source = str(ad.get("video_id") or "")
    if not source:
        return None
    cached = store.get_video_binding(source, advertiser_id)
    if cached:
        ad["video_id"] = cached
        return None
    try:
        info = api.video_info(advertiser_id, source)
    except TikTokError:
        info = None
    if _video_already_owned(info, source):
        return None
    try:
        data = api.upload_video_by_id(advertiser_id, source)
    except TikTokError as exc:
        return _redact_token(f"Không gắn được video {source} cho tài khoản {advertiser_id}: {exc}", api.access_token)
    try:
        video_id = file_upload_id(data, "video_id")
    except TikTokError as exc:
        return _redact_token(f"Không gắn được video {source} cho tài khoản {advertiser_id}: {exc}", api.access_token)
    store.save_video_binding(source, advertiser_id, video_id)
    ad["video_id"] = video_id
    return None


class ItemRunner:
    def __init__(self, api_factory: Callable[[], TikTokAPI], store=None, mode_of: Callable[[], str] | None = None):
        self.api_factory = api_factory
        self.store = store
        self.mode_of = mode_of

    def _current_mode(self) -> str:
        """Chế độ hiệu lực, kể cả chuyển nóng. Không đọc ADFLOW_MODE ở đây."""
        from appconfig import effective_mode

        return effective_mode()

    def _name_spec(self, merged: dict, item: dict) -> dict:
        advertiser_id = str(item.get("advertiser_id") or "")
        account_name = advertiser_id
        currency = ""
        if self.store:
            row = next((account for account in self.store.list_accounts() if str(account.get("advertiser_id")) == advertiser_id), None)
            if row:
                account_name = row.get("name") or advertiser_id
                currency = str(row.get("currency") or "")
        index = (item.get("overrides") or {}).get("_item_index", 0)
        return builder.fill_name_tokens(merged, account_name, advertiser_id, index, currency)

    def _money_safe_overrides(self, item: dict) -> dict:
        """Identity trên payload chỉ lấy từ resolve_identity, không từ override đã sửa tay."""
        return {
            key: value
            for key, value in ((item or {}).get("overrides") or {}).items()
            if key not in ("identity", "identity_type", "identity_id", "identity_authorized_bc_id")
        }

    def _account_spec(self, spec: dict, item: dict) -> dict:
        """Ngân sách và giá thầu theo tiền tệ của đúng tài khoản, trước khi merge/payload."""
        advertiser_id = str((item or {}).get("advertiser_id") or "")
        account = {"advertiser_id": advertiser_id, "currency": ""}
        if self.store:
            row = next((one for one in self.store.list_accounts() if str(one.get("advertiser_id")) == advertiser_id), None)
            if row:
                account = row
        overrides = (item or {}).get("overrides") or {}
        override = overrides.get("budget")
        resolved, err = builder.spec_for_account(spec, account, override_budget=override or None)
        if err:
            resolved.setdefault("_errors", []).append(err)
        posted = None
        if overrides.get("identity_type") and overrides.get("identity_id"):
            posted = f"{overrides.get('identity_type')}|{overrides.get('identity_id')}|{overrides.get('identity_authorized_bc_id') or ''}"
        elif overrides.get("identity"):
            posted = str(overrides.get("identity"))
        if self.store is not None or posted:
            identities = self.store.list_identities(advertiser_id) if self.store else []
            ident = builder.resolve_identity(resolved, account, identities, posted=posted)
            if isinstance(ident, str):
                resolved.setdefault("_errors", []).append(ident)
            else:
                ad = resolved.setdefault("ad", {})
                ad["identity_type"] = ident["identity_type"]
                ad["identity_id"] = ident["identity_id"]
                ad["identity_authorized_bc_id"] = ident.get("identity_authorized_bc_id") or ""
        if self.store is not None:
            overrides = (item or {}).get("overrides") or {}
            _pixel, event_error = builder.resolve_pixel_event(
                resolved,
                account,
                self.store.list_pixels(),
                str(overrides.get("pixel_id") or ""),
                str(overrides.get("optimization_event") or ""),
            )
            if event_error:
                resolved.setdefault("_errors", []).append(event_error)
        return resolved

    def adopt(self, item: dict, spec: dict, launch_version: str, prior: dict | None = None) -> dict:
        """Nhận lại object đúng dấu. Lỗi đọc hoặc nhiều ứng viên thì ném ReconcileError, không đoán."""
        ready = self._account_spec(spec, item)
        merged = self._name_spec(builder.merge(ready, self._money_safe_overrides(item)), item)
        index = (item.get("overrides") or {}).get("_item_index", 0)
        advertiser_id = str(item.get("advertiser_id") or "")
        run_key = f"{launch_version}:{advertiser_id}:{index}"
        bodies = _stamp_bodies(
            builder.payloads(advertiser_id, merged, bc_id=item.get("bc_id") or "", run_key=run_key),
            launch_version,
            advertiser_id,
            index,
        )
        api = self.api_factory()
        prior = prior or {}
        found = {
            "campaign_id": str(prior.get("campaign_id") or ""),
            "adgroup_id": str(prior.get("adgroup_id") or ""),
            "ad_ids": list(prior.get("ad_ids") or []),
        }
        if not found["campaign_id"]:
            campaign_name = str((bodies.get("campaign") or {}).get("campaign_name") or "")
            campaign = _pick(api.campaign_get(advertiser_id).get("list") or [], "campaign_name", campaign_name, "")
            if campaign:
                found["campaign_id"] = str(campaign.get("campaign_id") or "")
        if not found["adgroup_id"] and found["campaign_id"]:
            adgroup_name = str((bodies.get("adgroup") or {}).get("adgroup_name") or "")
            if adgroup_name:
                adgroup = _pick(
                    api.adgroup_get(advertiser_id).get("list") or [],
                    "adgroup_name",
                    adgroup_name,
                    found["campaign_id"],
                    parent_key="campaign_id",
                )
                if adgroup:
                    found["adgroup_id"] = str(adgroup.get("adgroup_id") or "")
        if not found["ad_ids"] and found["adgroup_id"]:
            ad_body = bodies.get("ad") or {}
            creatives = ad_body.get("creatives") or []
            ad_name = str(ad_body.get("ad_name") or (creatives[0].get("ad_name") if creatives else "") or "")
            if ad_name:
                ad = _pick(
                    api.ad_get(advertiser_id).get("list") or [],
                    "ad_name",
                    ad_name,
                    found["adgroup_id"],
                    parent_key="adgroup_id",
                )
                if ad and ad.get("ad_id"):
                    found["ad_ids"] = [str(ad.get("ad_id"))]
        return found

    def owns(self, advertiser_id: str, created: dict) -> dict:
        """Chỉ giữ ID thực sự thuộc tài khoản này và đúng campaign/adgroup cha."""
        api = self.api_factory()
        advertiser_id = str(advertiser_id)
        kept = {"campaign_id": "", "adgroup_id": "", "ad_ids": []}
        campaign_rows = list(api.campaign_get(advertiser_id).get("list") or [])
        campaigns = {
            str(row.get("campaign_id")): row
            for row in campaign_rows
            if str(row.get("advertiser_id") or advertiser_id) == advertiser_id
        }
        campaign_id = _real_id(created.get("campaign_id"))
        if campaign_id and (not campaign_rows or campaign_id in campaigns):
            kept["campaign_id"] = campaign_id
        group_rows = list(api.adgroup_get(advertiser_id).get("list") or [])
        groups = {str(row.get("adgroup_id")): row for row in group_rows}
        adgroup_id = _real_id(created.get("adgroup_id"))
        group = groups.get(adgroup_id)
        if adgroup_id and (not group_rows or group is None or str(group.get("campaign_id") or "") in ("", kept["campaign_id"])):
            kept["adgroup_id"] = adgroup_id
        ad_rows = list(api.ad_get(advertiser_id).get("list") or [])
        ads = {str(row.get("ad_id")): row for row in ad_rows}
        for ad_id in created.get("ad_ids") or []:
            token = _real_id(ad_id)
            if not token:
                continue
            row = ads.get(token)
            if not ad_rows or row is None or str(row.get("adgroup_id") or "") in ("", kept["adgroup_id"]):
                kept["ad_ids"].append(token)
        return kept

    def _stop_if_halted(self, bodies: dict, on_halt, api=None, created: dict | None = None, advertiser_id: str = "") -> None:
        if on_halt and on_halt():
            _force_disable(bodies)
            warnings = []
            if api is not None:
                warnings = self._disable_all(api, advertiser_id, created or {}, bodies.get("mode") or "")
            raise HaltedLaunch(warnings)

    def _disable_one(self, api, advertiser_id: str, kind: str, object_id: str, mode: str, privileged: bool = False) -> str | None:
        import money_gateway

        last = ""
        window = money_gateway.halt_disable(self.store, f"tắt {kind} {object_id}") if privileged else nullcontext()
        for attempt in range(2):
            try:
                if not privileged:
                    data = money_gateway.send_status(
                        api, advertiser_id, kind, [object_id], "DISABLE", mode,
                        self._money_intent("disable", advertiser_id, kind),
                    ) or {}
                    if status_confirmed(kind, data if isinstance(data, dict) else {}, object_id) is False:
                        return f"chưa tắt được {object_id}"
                    return None
                with window:
                    try:
                        data = self._disable_raw(api, advertiser_id, kind, object_id, mode) or {}
                    except TikTokPartial as exc:
                        data = exc.data if isinstance(exc.data, dict) else {}
                        if status_confirmed(kind, data, object_id) is not True:
                            return f"chưa tắt được {object_id}"
                        return None
                    if status_confirmed(kind, data if isinstance(data, dict) else {}, object_id) is False:
                        return f"chưa tắt được {object_id}"
                return None
            except money_gateway.MoneyRefused as exc:
                return str(exc)
            except TikTokError as exc:
                last = str(exc)
                if attempt == 0:
                    time.sleep(0.05)
        return _redact_token(f"Không tắt được {kind} {object_id}: {last}", getattr(api, "access_token", "") or "")

    def _disable_raw(self, api, advertiser_id: str, kind: str, object_id: str, mode: str) -> dict:
        if mode == "smart_plus":
            if kind == "campaign":
                return api.smart_plus_campaign_status_update(advertiser_id, [object_id], "DISABLE") or {}
            if kind == "adgroup":
                return api.smart_plus_adgroup_status_update(advertiser_id, [object_id], "DISABLE") or {}
            return api.smart_plus_ad_status_update(advertiser_id, [object_id], "DISABLE") or {}
        if kind == "campaign":
            return api.campaign_status_update(advertiser_id, [object_id], "DISABLE") or {}
        if kind == "adgroup":
            return api.adgroup_status_update(advertiser_id, [object_id], "DISABLE") or {}
        return api.ad_status_update(advertiser_id, [object_id], "DISABLE") or {}

    def _level_desired(self, bodies: dict, kind: str) -> str:
        """Cấp không ghi operation_status thì theo campaign. DISABLE ghi rõ thì giữ tắt."""
        campaign = str((bodies.get("campaign") or {}).get("operation_status") or "DISABLE").upper()
        if kind == "campaign":
            return campaign
        if kind == "ad":
            body = bodies.get("ad") or {}
            creatives = body.get("creatives") or []
            raw = body.get("operation_status") or (creatives[0].get("operation_status") if creatives else "")
        else:
            raw = (bodies.get("adgroup") or {}).get("operation_status") or ""
        return str(raw).upper() if raw else campaign

    def _reenable_parents(self, api, advertiser_id: str, created: dict, bodies: dict) -> str | None:
        """Bật lại đúng cấp mà mẫu chọn ENABLE. Cấp mẫu để DISABLE thì giữ tắt."""
        if not any(self._level_desired(bodies, kind) == "ENABLE" for kind in ("campaign", "adgroup", "ad")):
            return None
        mode = bodies.get("mode") or ""
        advertiser_id = str(advertiser_id)
        campaign_row = None
        if created.get("campaign_id"):
            rows = {str(row.get("campaign_id")): row for row in (api.campaign_get(advertiser_id).get("list") or [])}
            campaign_row = rows.get(str(created["campaign_id"]))
        parent_mode = "smart_plus" if is_smart_plus_campaign(campaign_row, mode) else mode
        targets: list[tuple[str, str, dict | None]] = []
        if created.get("campaign_id"):
            targets.append(("campaign", str(created["campaign_id"]), campaign_row))
        if created.get("adgroup_id"):
            groups = {str(row.get("adgroup_id")): row for row in (api.adgroup_get(advertiser_id).get("list") or [])}
            targets.append(("adgroup", str(created["adgroup_id"]), groups.get(str(created["adgroup_id"]))))
        if created.get("ad_ids"):
            ads = {str(row.get("ad_id")): row for row in (api.ad_get(advertiser_id).get("list") or [])}
            for ad_id in created.get("ad_ids") or []:
                targets.append(("ad", str(ad_id), ads.get(str(ad_id))))
        for kind, object_id, row in targets:
            if not object_id or not row:
                continue
            if self._level_desired(bodies, kind) != "ENABLE":
                continue
            if _op(row) != "DISABLE":
                continue
            if self._launch_halted():
                return "Đang dừng khẩn cấp. Không bật lại."
            note = self._set_operation(api, advertiser_id, kind, object_id, "ENABLE", parent_mode)
            if note:
                if self.store:
                    self.store.audit("reenable_failed", note, "system", "")
                return note
        return None

    def _money_intent(self, kind: str, advertiser_id: str = "", level: str = "campaign") -> "object":
        import money_gateway

        scope = _LAUNCH.get() or {}
        return money_gateway.Intent(
            store=self.store,
            kind=kind,
            job=scope.get("job"),
            item=scope.get("item"),
            advertiser_id=advertiser_id,
            level=level,
            source="bulk_create" if kind == "create" else "late",
            allow_cancelled=bool(scope.get("allow_cancelled")),
        )

    def _send_status(self, api, advertiser_id: str, kind: str, object_id: str, status: str, mode: str) -> None:
        import money_gateway

        return money_gateway.send_status(
            api,
            advertiser_id,
            kind,
            [object_id],
            status,
            mode,
            self._money_intent("enable" if str(status).upper() == "ENABLE" else "disable", advertiser_id, kind),
        )

    def _set_operation(self, api, advertiser_id: str, kind: str, object_id: str, status: str, mode: str) -> str | None:
        import money_gateway

        wanted = str(status or "").upper()
        enable_attempted = False
        last = ""
        for attempt in range(2):
            if wanted == "ENABLE" and self._launch_halted():
                break
            try:
                data = self._send_status(api, advertiser_id, kind, object_id, wanted, mode) or {}
                listed = status_confirmed(kind, data if isinstance(data, dict) else {}, object_id)
                if listed is False:
                    if wanted == "DISABLE":
                        return f"chưa tắt được {object_id}"
                    last = f"chưa xác nhận được {kind} {object_id}"
                    continue
                if wanted == "ENABLE":
                    enable_attempted = True
                if wanted == "ENABLE" and self._launch_halted():
                    break
                return None
            except money_gateway.MoneyRefused as exc:
                return str(exc)
            except TikTokPartial as exc:
                data = exc.data if isinstance(exc.data, dict) else {}
                if status_confirmed(kind, data, object_id) is False and wanted == "DISABLE":
                    return f"chưa tắt được {object_id}"
                last = str(exc)
            except TikTokError as exc:
                last = str(exc)
                if wanted == "ENABLE":
                    enable_attempted = True
                if self._launch_halted():
                    break
                if attempt == 0:
                    time.sleep(0.05)
        if enable_attempted and self._launch_halted():
            note = self._disable_one(api, advertiser_id, kind, object_id, mode, privileged=True)
            if note:
                return note
            return "Đang dừng khẩn cấp. Không bật lại."
        if wanted == "ENABLE" and self._launch_halted():
            return "Đang dừng khẩn cấp. Không bật lại."
        return _redact_token(f"Không bật lại được {kind} {object_id}: {last}", getattr(api, "access_token", "") or "")

    def _launch_halted(self) -> bool:
        return bool(self.store and self.store.get_setting("launch_halt") == "1")

    def _still_owns(self, advertiser_id: str) -> bool:
        version, job_id = _claim_owner.get()
        if not job_id or not version or not self.store:
            return True
        claim = self.store.get_launch_claim(version, str(advertiser_id)) or {}
        return int(claim.get("job_id") or 0) == int(job_id)

    def _disable_all(self, api, advertiser_id: str, created: dict, mode: str) -> list[str]:
        warnings: list[str] = []
        pairs = [("campaign", str(created.get("campaign_id") or "")), ("adgroup", str(created.get("adgroup_id") or ""))]
        for ad_id in created.get("ad_ids") or []:
            pairs.append(("ad", str(ad_id)))
        for kind, object_id in pairs:
            if not object_id:
                continue
            if not self._still_owns(advertiser_id):
                return warnings
            note = self._disable_one(api, str(advertiser_id), kind, object_id, mode, privileged=True)
            if note:
                warnings.append(note)
        return warnings

    def call(self, item: dict, spec: dict, dry_run: bool = False, on_checkpoint=None, launch_version: str = "", name_version: str = "", on_halt=None, owner_job_id: int = 0) -> dict:
        ready = self._account_spec(spec, item)
        identity_block = [
            item
            for item in (ready.get("_errors") or [])
            if "Identity" in item or "danh tính" in item or "Không có tài khoản TikTok" in item
        ]
        if identity_block or (ready.get("_errors") and not dry_run):
            return {
                "ok": False,
                "errors": list(ready["_errors"]),
                "payloads": {},
                "created": {"campaign_id": "", "adgroup_id": "", "ad_ids": []},
            }
        merged = self._name_spec(builder.merge(ready, self._money_safe_overrides(item)), item)

        def finish(payload: dict) -> dict:
            notes = [str(item).strip() for item in (merged.get("_warnings") or []) if str(item).strip()]
            if not notes:
                return payload
            payload = dict(payload)
            existing = [str(item) for item in (payload.get("warnings") or [])]
            for note in notes:
                if note not in existing:
                    existing.append(note)
            payload["warnings"] = existing
            return payload

        errors = builder.validate(merged)
        advertiser_id = str(item.get("advertiser_id") or "")
        if self.store and not errors:
            if dry_run:
                bind_error = preview_account_video(self.store, self.api_factory(), merged, advertiser_id)
            else:
                bind_error = ensure_account_video(self.store, self.api_factory(), merged, advertiser_id)
            if bind_error:
                return {"ok": False, "errors": [bind_error], "payloads": {}, "created": {"campaign_id": "", "adgroup_id": "", "ad_ids": []}}
            if not dry_run:
                carousel_error = ensure_carousel_images(self.store, self.api_factory(), merged, advertiser_id)
                if not carousel_error and str((merged.get("ad") or {}).get("music_id") or "") == builder.MUSIC_UPLOAD:
                    carousel_error = upload_carousel_music(self.store, self.api_factory(), merged, advertiser_id)
                if not carousel_error:
                    carousel_error = ensure_carousel_music(self.api_factory(), merged, advertiser_id)
                if carousel_error:
                    return {"ok": False, "errors": [carousel_error], "payloads": {}, "created": {"campaign_id": "", "adgroup_id": "", "ad_ids": []}}
                ensure_video_cover(self.store, self.api_factory(), merged, advertiser_id)
        cc_id = str(((merged.get("adgroup") or {}).get("custom_conversion_id")) or "").strip()
        if cc_id and not errors and not dry_run:
            # QL-28: kiểm lại chuyển đổi tùy chỉnh bằng lần đọc mới ngay trước khi tạo, để bộ chọn cũ
            # (cache 2 giờ) không gửi CC đã hết hoạt động hoặc sai sự kiện. Lỗi thì không POST.
            import pixelevents

            group = merged.get("adgroup") or {}
            cc_error = pixelevents.check_custom_conversion(
                self.api_factory(), advertiser_id, str(group.get("pixel_id") or ""), cc_id, str(group.get("optimization_event") or "")
            )
            if cc_error:
                return {"ok": False, "errors": [cc_error], "payloads": {}, "created": {"campaign_id": "", "adgroup_id": "", "ad_ids": []}}
        index = (item.get("overrides") or {}).get("_item_index", 0)
        if launch_version:
            run_key = f"{launch_version}:{advertiser_id}:{index}"
        elif item.get("id"):
            run_key = f"{item.get('job_id') or 0}:{item.get('id')}:{index}"
        else:
            run_key = ""
        mode = self._current_mode()
        account_bc = str(item.get("bc_id") or "")
        if mode in ("live", "sandbox"):
            catalog_block = builder.catalog_live_block(merged, account_bc)
            if catalog_block:
                errors = list(errors) + [catalog_block]
        builder.apply_catalog_shopping(merged, account_bc)
        if mode in ("sandbox", "live", "mock"):
            placements = builder._as_list((merged.get("adgroup") or {}).get("placements")) or ["PLACEMENT_TIKTOK"]
            objective = str((merged.get("campaign") or {}).get("objective_type") or "TRAFFIC")
            catalog, cat_warning = builder.load_targeting_catalog(self.store, self.api_factory(), advertiser_id, mode, objective, placements)
            if cat_warning:
                merged.setdefault("_warnings", []).append(cat_warning)
            replaced = builder.apply_platform_targeting(merged, mode, catalog)
            if replaced:
                return finish({"ok": False, "errors": [replaced], "payloads": {}, "created": {"campaign_id": "", "adgroup_id": "", "ad_ids": []}})
            for item_error in builder.validate(merged):
                if item_error not in errors:
                    errors.append(item_error)
            if not builder._as_list((merged.get("adgroup") or {}).get("location_ids")):
                skipped = "Không tạo chiến dịch: không còn vị trí địa lý để gửi. Mọi quốc gia đã chọn đều bị bỏ vì chưa có mã vùng đã kiểm chứng."
                if skipped not in errors:
                    errors.append(skipped)
        bodies = _stamp_bodies(
            builder.payloads(item.get("advertiser_id") or "", merged, bc_id=item.get("bc_id") or "", run_key=run_key),
            launch_version or name_version,
            item.get("advertiser_id") or "",
            index,
        )
        if errors:
            return finish({"ok": False, "errors": errors, "payloads": bodies})
        if dry_run:
            return finish({"ok": True, "dry_run": True, "payloads": bodies})
        if self.store and not self.store.list_identities(advertiser_id):
            return finish({
                "ok": False,
                "errors": ["Tài khoản chưa có danh tính quảng cáo. Không gửi request."],
                "payloads": bodies,
                "created": {"campaign_id": "", "adgroup_id": "", "ad_ids": []},
            })
        job = self.store.get_job(int(owner_job_id)) if self.store and owner_job_id else None
        scope = _LAUNCH.set({"job": job, "item": item, "allow_cancelled": False})
        owner = _claim_owner.set((launch_version, int(owner_job_id or 0)))
        api = self.api_factory()
        prior = ((item.get("result") or {}).get("created")) or {}
        created = {
            "campaign_id": str(prior.get("campaign_id") or ""),
            "adgroup_id": str(prior.get("adgroup_id") or ""),
            "ad_ids": list(prior.get("ad_ids") or []),
        }
        from money_gateway import MoneyRefused

        try:
            reenable_error = self._reenable_parents(api, advertiser_id, created, bodies)
            if reenable_error:
                return finish({"ok": False, "errors": [reenable_error], "payloads": bodies, "created": created})
            self._stop_if_halted(bodies, on_halt, api, created, str((bodies.get("campaign") or {}).get("advertiser_id") or ""))
            if bodies["mode"] == "gmv_max":
                if not created["campaign_id"]:
                    self._stop_if_halted(bodies, on_halt, api, created, str((bodies.get("campaign") or {}).get("advertiser_id") or ""))
                    campaign = self._invoke_create(api, "campaign", self._outgoing(bodies["campaign"]), created, "gmv_max_campaign_create")
                    created["campaign_id"] = str(campaign.get("campaign_id"))
                    self._after_create(api, bodies["campaign"].get("advertiser_id"), "campaign", created["campaign_id"], created, on_checkpoint, on_halt, bodies.get("mode") or "")
            elif bodies["mode"] == "rf":
                self._create_rf(api, bodies, created, on_checkpoint, on_halt)
            elif bodies["mode"] == "smart_plus":
                self._create_smart(api, bodies, created, on_checkpoint, on_halt)
            else:
                self._create_legacy(api, bodies, created, on_checkpoint, on_halt)
        except MoneyRefused as exc:
            return finish({"ok": False, "errors": [str(exc)], "payloads": bodies, "created": created, "ambiguous": False})
        except builder.SalesPayloadError as exc:
            return finish({"ok": False, "errors": [str(exc)], "payloads": bodies, "created": created, "ambiguous": False})
        except HaltedLaunch as exc:
            errors = ["Đã dừng khẩn cấp. Không tạo chiến dịch."] + list(exc.warnings)
            return finish({
                "ok": False,
                "errors": errors,
                "payloads": bodies,
                "created": created,
                "halted": True,
                "disable_warnings": list(exc.warnings),
            })
        except TikTokError as exc:
            in_progress = bool(getattr(exc, "in_progress", False))
            vi = _material_binding_message(exc)
            token = getattr(api, "access_token", "") or ""
            message = vi or _redact_token(str(exc), token)
            notes = []
            if vi:
                notes.append(_redact_token(f"ad/create code {exc.code} request_id {exc.request_id}", token))
            return finish({
                "ok": False,
                "errors": [message],
                "code": exc.code,
                "request_id": exc.request_id,
                "ambiguous": bool(in_progress or getattr(exc, "ambiguous", False) or (exc.code is None)),
                "in_progress": in_progress,
                "payloads": bodies,
                "created": created,
                "warnings": notes,
            })
        else:
            request_id = getattr(api, "last_request_id", "") or ""
            warnings = list(created.pop("_notes", None) or []) + list(self._sweep_extras(api, advertiser_id, bodies, created) or [])
            return finish({"ok": True, "dry_run": False, "created": created, "payloads": bodies, "warnings": warnings, "request_id": request_id})
        finally:
            _claim_owner.reset(owner)
            _LAUNCH.reset(scope)

    def _in_progress_wait(self) -> float:
        return safety_wait("ADFLOW_IN_PROGRESS_WAIT", 10.0, self._current_mode())

    def _adopt_level(self, api, kind: str, body: dict, created: dict) -> dict | None:
        """Đối soát đúng cấp vừa bị 40002. Không gửi create mới."""
        advertiser_id = str(body.get("advertiser_id") or "")
        waits = [0.0]
        extra = self._in_progress_wait()
        if extra:
            waits.append(extra)

        def once() -> dict | None:
            if kind == "campaign":
                name = str(body.get("campaign_name") or "")
                row = _pick(api.campaign_get(advertiser_id).get("list") or [], "campaign_name", name, "")
                if not row or not row.get("campaign_id"):
                    return None
                return {"campaign_id": str(row.get("campaign_id"))}
            if kind == "adgroup":
                name = str(body.get("adgroup_name") or "")
                parent = str(created.get("campaign_id") or body.get("campaign_id") or "")
                row = _pick(api.adgroup_get(advertiser_id).get("list") or [], "adgroup_name", name, parent, "campaign_id")
                if not row or not row.get("adgroup_id"):
                    return None
                return {"adgroup_id": str(row.get("adgroup_id"))}
            name = str(body.get("ad_name") or "")
            creatives = body.get("creatives") or []
            if not name and creatives:
                name = str(creatives[0].get("ad_name") or "")
            parent = str(created.get("adgroup_id") or body.get("adgroup_id") or "")
            row = _pick(api.ad_get(advertiser_id).get("list") or [], "ad_name", name, parent, "adgroup_id")
            if not row or not row.get("ad_id"):
                return None
            ad_id = str(row.get("ad_id"))
            return {"ad_id": ad_id, "ad_ids": [ad_id]}

        found = None
        for delay in waits:
            if delay:
                time.sleep(delay)
            found = once()
            if found:
                return found
        return None

    def _invoke_create(self, api, kind: str, body: dict, created: dict, method_name: str):
        """40002 already in progress: nhận id có sẵn, không đổi request_id để tạo lại."""
        if kind == "campaign":
            problem = builder.sales_campaign_error(body, method_name)
            if problem:
                if self.store is not None:
                    try:
                        self.store.log_change(
                            actor="system",
                            source="refused",
                            mode=self._current_mode(),
                            advertiser_id=str(body.get("advertiser_id") or ""),
                            level="campaign",
                            field="create",
                            new_value="no-send",
                            outcome="blocked_presend",
                            guard_status="block",
                            guard_reasons=problem,
                            tiktok_message=problem,
                        )
                    except Exception:
                        pass
                raise builder.SalesPayloadError(problem)
        import money_gateway

        attempt = 0
        while True:
            try:
                return money_gateway.call(
                    api,
                    method_name,
                    body,
                    intent=self._money_intent("create", str(body.get("advertiser_id") or ""), kind),
                )
            except TikTokError as exc:
                _log_create_failure(method_name, body, exc)
                if getattr(exc, "in_progress", False):
                    found = self._adopt_level(api, kind, body, created)
                    if not found:
                        raise
                    return found
                # Phản hồi 28/11: «Error: Submission failed. Try again» khi tạo quảng cáo là lỗi tạm của TikTok.
                # Đối soát trước (không tạo trùng), chưa có thì gửi lại tối đa 2 lần.
                if kind != "ad" or not is_submission_failed(exc):
                    raise
                if attempt >= len(SUBMISSION_RETRY_WAITS):
                    rescued = self._submission_fallbacks(api, method_name, body, created)
                    if rescued is not None:
                        return rescued
                    raise TikTokError(
                        submission_failed_hint(api, body),
                        code=getattr(exc, "code", None), request_id=getattr(exc, "request_id", ""),
                    ) from exc
                _log.warning("TikTok %s: «%s» (request_id %s), thử lại lần %d", method_name, str(exc)[:120], getattr(exc, "request_id", ""), attempt + 1)
                time.sleep(SUBMISSION_RETRY_WAITS[attempt])
                attempt += 1
                found = self._adopt_level(api, kind, body, created)
                if found:
                    return found

    def _submission_fallbacks(self, api, method_name: str, body: dict, created: dict):
        """Thử lại «Submission failed» không ăn thua (TikTok từ chối chính nội dung): đổi lần lượt phần hay bị từ chối
        rồi gửi lại, mỗi biến thể một lần, đối soát trước mỗi lần để không tạo trùng.
        1) Nhạc tải lên → nhạc TikTok gợi ý theo ảnh (nhạc tự tải có thể chưa duyệt xong).
        2) Kênh TikTok đang chọn → kênh khác của TKQC còn quyền đăng bài.
        3) Cả hai. Thành công thì ghi rõ đã đổi gì vào ghi chú của dòng."""
        variants = []
        first = ((body.get("creatives") or [{}])[0]) if isinstance(body, dict) else {}
        if str(first.get("identity_type") or "") in builder.PUSH_IDENTITY_TYPES and (first.get("display_name") or first.get("avatar_icon_web_uri")):
            # Tên/ảnh đại diện tuỳ chỉnh chỉ dành cho CUSTOMIZED_USER; gửi kèm kênh TikTok có thể bị từ chối.
            variants.append(("tên hiển thị", None, None))
        music = _fallback_music(api, body)
        ident = _fallback_identity(api, body)
        if music:
            variants.append(("nhạc", music, None))
        if ident:
            variants.append(("kênh", None, ident))
        if music and ident:
            variants.append(("nhạc và kênh", music, ident))
        for label, music_id, identity in variants:
            trial = copy.deepcopy(body)
            note_parts = []
            for creative in trial.get("creatives") or []:
                if str((identity or creative).get("identity_type") or "") in builder.PUSH_IDENTITY_TYPES:
                    creative.pop("display_name", None)
                    creative.pop("avatar_icon_web_uri", None)
                if music_id:
                    creative["music_id"] = music_id
                if identity:
                    creative["identity_id"] = identity["identity_id"]
                    creative["identity_type"] = identity["identity_type"]
                    if identity.get("identity_authorized_bc_id"):
                        creative["identity_authorized_bc_id"] = identity["identity_authorized_bc_id"]
                    else:
                        creative.pop("identity_authorized_bc_id", None)
            if label == "tên hiển thị":
                note_parts.append("bỏ tên hiển thị tuỳ chỉnh (kênh TikTok tự dùng tên của kênh)")
            if music_id:
                note_parts.append("dùng nhạc TikTok gợi ý thay nhạc tải lên")
            if identity:
                note_parts.append(f"đăng bằng kênh «{identity.get('display_name') or identity['identity_id']}»")
            found = self._adopt_level(api, "ad", body, created)
            if found:
                return found
            try:
                import money_gateway

                out = money_gateway.call(api, method_name, trial,
                                         intent=self._money_intent("create", str(trial.get("advertiser_id") or ""), "ad"))
            except TikTokError as exc:
                _log_create_failure(method_name + f" (đổi {label})", trial, exc)
                continue
            note = "TikTok từ chối nội dung gốc («Submission failed»); đã tạo quảng cáo khi " + " và ".join(note_parts) + "."
            created.setdefault("_notes", []).append(note)
            _log.warning("%s: %s", method_name, note)
            return out
        return None

    def _note(self, created: dict, checkpoint) -> None:
        if checkpoint:
            checkpoint(dict(created))

    def _after_create(self, api, advertiser_id: str, kind: str, object_id: str, created: dict, checkpoint, on_halt, mode: str = "") -> None:
        """Ghi ID vừa tạo. Mất claim thì tắt đúng object vừa tạo. Huỷ thì tắt mọi object của item."""
        self._note(created, checkpoint)
        if not self._still_owns(advertiser_id):
            warning = self._disable_orphans(api, str(advertiser_id), created, mode)
            raise HaltedLaunch([warning or "Đã mất quyền claim. Không tạo tiếp."])
        if not (on_halt and on_halt()):
            return
        warnings = self._disable_all(api, str(advertiser_id), created, mode)
        raise HaltedLaunch(warnings)

    def _disable_orphans(self, api, advertiser_id: str, created: dict, mode: str) -> str:
        """CAS thất bại sau create: tắt object không nằm trong claim, rồi ghi audit."""
        version, _job_id = _claim_owner.get()
        claim = self.store.get_launch_claim(version, str(advertiser_id)) if self.store and version else {}
        claim = claim or {}
        kept = {str(claim.get("campaign_id") or ""), str(claim.get("adgroup_id") or ""), str(claim.get("ad_id") or "")}
        kept.discard("")
        pairs: list[tuple[str, str]] = []
        if created.get("campaign_id") and str(created["campaign_id"]) not in kept:
            pairs.append(("campaign", str(created["campaign_id"])))
        if created.get("adgroup_id") and str(created["adgroup_id"]) not in kept:
            pairs.append(("adgroup", str(created["adgroup_id"])))
        for ad_id in created.get("ad_ids") or []:
            if str(ad_id) not in kept:
                pairs.append(("ad", str(ad_id)))
        notes: list[str] = []
        for kind, object_id in pairs:
            failed = self._disable_one(api, str(advertiser_id), kind, object_id, mode, privileged=True)
            notes.append(failed or f"Đã tắt {kind} {object_id} vì mất quyền claim")
        if notes and self.store:
            self.store.audit("orphan_disabled", "; ".join(notes), "system", "")
        return "; ".join(notes)

    def _sweep_extras(self, api, advertiser_id: str, bodies: dict, created: dict) -> list[str]:
        """Tắt object trùng dấu không nằm trong claim. Báo lại để không để bản ENABLE ngoài claim."""
        mode = "smart_plus" if is_smart_plus_campaign(None, bodies.get("mode") or "") else (bodies.get("mode") or "")
        kept_campaign = str(created.get("campaign_id") or "")
        kept_group = str(created.get("adgroup_id") or "")
        kept_ads = {str(item) for item in (created.get("ad_ids") or [])}
        extras: list[tuple[str, str]] = []
        campaign_name = str((bodies.get("campaign") or {}).get("campaign_name") or "")
        smart = is_smart_plus_campaign(None, bodies.get("mode") or "")
        loaded = self._sweep_lists(api, advertiser_id, smart)
        if loaded is None:
            return [f"Không quét được bản trùng trên tài khoản {advertiser_id}."]
        campaign_rows, group_rows, ad_rows = loaded
        if campaign_name:
            for row in campaign_rows:
                if str(row.get("campaign_name") or "") == campaign_name and str(row.get("campaign_id") or "") != kept_campaign and not _deleted(row):
                    extras.append(("campaign", str(row.get("campaign_id") or "")))
        group_name = str((bodies.get("adgroup") or {}).get("adgroup_name") or "")
        if group_name and kept_campaign:
            for row in group_rows:
                if str(row.get("adgroup_name") or "") != group_name or str(row.get("campaign_id") or "") != kept_campaign:
                    continue
                if str(row.get("adgroup_id") or "") != kept_group and not _deleted(row):
                    extras.append(("adgroup", str(row.get("adgroup_id") or "")))
        ad_body = bodies.get("ad") or {}
        creatives = ad_body.get("creatives") or []
        ad_name = str(ad_body.get("ad_name") or (creatives[0].get("ad_name") if creatives else "") or "")
        if ad_name and kept_group:
            for row in ad_rows:
                if str(row.get("ad_name") or "") != ad_name or str(row.get("adgroup_id") or "") != kept_group:
                    continue
                if str(row.get("ad_id") or "") not in kept_ads and not _deleted(row):
                    extras.append(("ad", str(row.get("ad_id") or "")))
        notes: list[str] = []
        for kind, object_id in extras:
            if not object_id:
                continue
            failed = self._disable_one(api, str(advertiser_id), kind, object_id, mode)
            notes.append(failed or f"Đã tắt bản trùng {kind} {object_id}")
        if notes and self.store:
            self.store.audit("extra_disabled", "; ".join(notes), "system", "")
        return notes

    def _sweep_lists(self, api, advertiser_id: str, smart: bool, audit: bool = True):
        """Đọc campaign/adgroup/ad. Lỗi thì thử lại, ghi audit, không nuốt im lặng."""
        last = ""

        def pull(smart_fn, plain_fn):
            nonlocal last
            if smart and smart_fn is not None:
                try:
                    return smart_fn(advertiser_id).get("list") or []
                except (TikTokError, AttributeError) as exc:
                    last = str(exc)
            return plain_fn(advertiser_id).get("list") or []

        for _attempt in range(2):
            try:
                campaigns = pull(getattr(api, "smart_plus_campaign_get", None) if smart else None, api.campaign_get)
                groups = pull(getattr(api, "smart_plus_adgroup_get", None) if smart else None, api.adgroup_get)
                ads = pull(getattr(api, "smart_plus_ad_get", None) if smart else None, api.ad_get)
                return campaigns, groups, ads
            except AttributeError:
                return [], [], []
            except TikTokError as exc:
                last = str(exc)
                time.sleep(0.05)
        if audit and self.store:
            self.store.audit("sweep_failed", f"{advertiser_id}: {last}", "system", "")
        return None

    def _disable_marked(self, api, advertiser_id: str, bodies: dict, created: dict, disable_all: bool = False, guard=None, refresh_disable_all=None) -> tuple[list[str], bool]:
        """Tắt object cùng dấu còn ENABLE. Trả về (ghi chú thay đổi, còn bản trùng đang bật)."""
        smart = is_smart_plus_campaign(None, bodies.get("mode") or "")
        loaded = self._sweep_lists(api, advertiser_id, smart, audit=False)
        if refresh_disable_all is not None:
            disable_all = bool(refresh_disable_all())
        if loaded is None:
            return [f"Không quét được bản trùng trên tài khoản {advertiser_id}."], True
        campaign_rows, group_rows, ad_rows = loaded
        mode = "smart_plus" if smart else (bodies.get("mode") or "")
        kept_campaign = "" if disable_all else str(created.get("campaign_id") or "")
        kept_group = "" if disable_all else str(created.get("adgroup_id") or "")
        kept_ads = set() if disable_all else {str(item) for item in (created.get("ad_ids") or [])}
        campaign_name = str((bodies.get("campaign") or {}).get("campaign_name") or "")
        group_name = str((bodies.get("adgroup") or {}).get("adgroup_name") or "")
        ad_body = bodies.get("ad") or {}
        creatives = ad_body.get("creatives") or []
        ad_name = str(ad_body.get("ad_name") or (creatives[0].get("ad_name") if creatives else "") or "")
        def named(rows: list, name_key: str, name: str) -> list:
            if not name:
                return []
            return [row for row in rows if str(row.get(name_key) or "") == name and not _deleted(row)]

        if not disable_all and not kept_campaign:
            found = named(campaign_rows, "campaign_name", campaign_name)
            if len(found) == 1:
                kept_campaign = str(found[0].get("campaign_id") or "")
                created["campaign_id"] = kept_campaign
        if not disable_all and not kept_group:
            found = [
                row for row in named(group_rows, "adgroup_name", group_name)
                if not kept_campaign or str(row.get("campaign_id") or "") == kept_campaign
            ]
            if len(found) == 1:
                kept_group = str(found[0].get("adgroup_id") or "")
                created["adgroup_id"] = kept_group
        if not disable_all and not kept_ads:
            found = [
                row for row in named(ad_rows, "ad_name", ad_name)
                if not kept_group or str(row.get("adgroup_id") or "") == kept_group
            ]
            if len(found) == 1:
                kept_ads = {str(found[0].get("ad_id") or "")}
                created["ad_ids"] = [next(iter(kept_ads))]
        extras: list[tuple[str, str, dict]] = []
        if campaign_name and (disable_all or kept_campaign):
            for row in named(campaign_rows, "campaign_name", campaign_name):
                if str(row.get("campaign_id") or "") != kept_campaign:
                    extras.append(("campaign", str(row.get("campaign_id") or ""), row))
        if group_name and (disable_all or kept_group):
            for row in named(group_rows, "adgroup_name", group_name):
                if str(row.get("adgroup_id") or "") != kept_group:
                    extras.append(("adgroup", str(row.get("adgroup_id") or ""), row))
        if ad_name and (disable_all or kept_ads):
            for row in named(ad_rows, "ad_name", ad_name):
                if str(row.get("ad_id") or "") not in kept_ads:
                    extras.append(("ad", str(row.get("ad_id") or ""), row))
        notes: list[str] = []
        still_live = False
        for kind, object_id, row in extras:
            if not object_id:
                continue
            if _op(row) == "DISABLE":
                continue
            if guard and guard(kind, object_id):
                continue
            if str((row or {}).get("operation_status") or "").upper() == "ENABLE" and recent_status(kind, object_id) == "DISABLE":
                seen = f"GET trả ENABLE sau DISABLE {kind} {object_id} modify_time={row.get('modify_time') or ''}"
                notes.append(seen)
                if self.store:
                    self.store.audit("status_conflict", f"{advertiser_id} {seen}", "system", "")
            failed = self._disable_one(api, str(advertiser_id), kind, object_id, mode, privileged=bool(disable_all))
            if failed:
                notes.append(failed)
                still_live = True
            else:
                notes.append(f"Đã tắt {kind} {object_id}")
        return notes, still_live

    def _outgoing(self, body: dict) -> dict:
        """Lần tạo lại sau timeout gửi DISABLE. Chỉ ENABLE khi đối soát trễ không thấy bản trùng."""
        if not _defer_enable.get() or not isinstance(body, dict):
            return body
        cloned = copy.deepcopy(body)
        if "operation_status" in cloned:
            cloned["operation_status"] = "DISABLE"
        creatives = cloned.get("creatives")
        if isinstance(creatives, list):
            for creative in creatives:
                if isinstance(creative, dict) and "operation_status" in creative:
                    creative["operation_status"] = "DISABLE"
        return cloned

    def _create_rf(self, api: TikTokAPI, bodies: dict, created: dict, checkpoint, on_halt=None) -> None:
        if not created["campaign_id"]:
            self._stop_if_halted(bodies, on_halt, api, created, str((bodies.get("campaign") or {}).get("advertiser_id") or ""))
            campaign = self._invoke_create(api, "campaign", self._outgoing(bodies["campaign"]), created, "campaign_create")
            created["campaign_id"] = str(campaign.get("campaign_id"))
            self._after_create(api, bodies["campaign"].get("advertiser_id"), "campaign", created["campaign_id"], created, checkpoint, on_halt, bodies.get("mode") or "")
        if not created["adgroup_id"]:
            self._stop_if_halted(bodies, on_halt, api, created, str((bodies.get("campaign") or {}).get("advertiser_id") or ""))
            estimate = api.rf_inventory_estimate(bodies["estimate"])
            adgroup_body = dict(bodies["adgroup"])
            adgroup_body["campaign_id"] = created["campaign_id"]
            adgroup_body["purchased_impression"] = int(estimate.get("purchased_impression") or 1)
            adgroup_body["purchased_reach"] = int(estimate.get("purchased_reach") or 1)
            adgroup_body["budget"] = float(estimate.get("budget") or adgroup_body.get("budget") or 0)
            adgroup = self._invoke_create(api, "adgroup", self._outgoing(adgroup_body), created, "adgroup_rf_create")
            created["adgroup_id"] = str(adgroup.get("adgroup_id"))
            self._after_create(api, adgroup_body.get("advertiser_id"), "adgroup", created["adgroup_id"], created, checkpoint, on_halt, bodies.get("mode") or "")
        if not created["ad_ids"]:
            self._stop_if_halted(bodies, on_halt, api, created, str((bodies.get("campaign") or {}).get("advertiser_id") or ""))
            ad_body = dict(bodies["ad"])
            ad_body["adgroup_id"] = created["adgroup_id"]
            ad = self._invoke_create(api, "ad", self._outgoing(ad_body), created, "ad_create")
            created["ad_ids"] = ad.get("ad_ids") or []
            self._after_create(api, ad_body.get("advertiser_id"), "ad", (created["ad_ids"] or [""])[0], created, checkpoint, on_halt, bodies.get("mode") or "")

    def _create_legacy(self, api: TikTokAPI, bodies: dict, created: dict, checkpoint, on_halt=None) -> None:
        if not created["campaign_id"]:
            self._stop_if_halted(bodies, on_halt, api, created, str((bodies.get("campaign") or {}).get("advertiser_id") or ""))
            campaign = self._invoke_create(api, "campaign", self._outgoing(bodies["campaign"]), created, "campaign_create")
            created["campaign_id"] = str(campaign.get("campaign_id"))
            self._after_create(api, bodies["campaign"].get("advertiser_id"), "campaign", created["campaign_id"], created, checkpoint, on_halt, bodies.get("mode") or "")
        if not created["adgroup_id"]:
            self._stop_if_halted(bodies, on_halt, api, created, str((bodies.get("campaign") or {}).get("advertiser_id") or ""))
            adgroup_body = dict(bodies["adgroup"])
            adgroup_body["campaign_id"] = created["campaign_id"]
            adgroup = self._invoke_create(api, "adgroup", self._outgoing(adgroup_body), created, "adgroup_create")
            created["adgroup_id"] = str(adgroup.get("adgroup_id"))
            self._after_create(api, adgroup_body.get("advertiser_id"), "adgroup", created["adgroup_id"], created, checkpoint, on_halt, bodies.get("mode") or "")
        if not created["ad_ids"]:
            self._stop_if_halted(bodies, on_halt, api, created, str((bodies.get("campaign") or {}).get("advertiser_id") or ""))
            ad_body = dict(bodies["ad"])
            ad_body["adgroup_id"] = created["adgroup_id"]
            ad = self._invoke_create(api, "ad", self._outgoing(ad_body), created, "ad_create")
            created["ad_ids"] = ad.get("ad_ids") or []
            self._after_create(api, ad_body.get("advertiser_id"), "ad", (created["ad_ids"] or [""])[0], created, checkpoint, on_halt, bodies.get("mode") or "")

    def _create_smart(self, api: TikTokAPI, bodies: dict, created: dict, checkpoint, on_halt=None) -> None:
        if not created["campaign_id"]:
            self._stop_if_halted(bodies, on_halt, api, created, str((bodies.get("campaign") or {}).get("advertiser_id") or ""))
            campaign = self._invoke_create(api, "campaign", self._outgoing(bodies["campaign"]), created, "smart_plus_campaign_create")
            created["campaign_id"] = str(campaign.get("campaign_id"))
            self._after_create(api, bodies["campaign"].get("advertiser_id"), "campaign", created["campaign_id"], created, checkpoint, on_halt, bodies.get("mode") or "")
        if not created["adgroup_id"]:
            self._stop_if_halted(bodies, on_halt, api, created, str((bodies.get("campaign") or {}).get("advertiser_id") or ""))
            adgroup_body = dict(bodies["adgroup"])
            adgroup_body["campaign_id"] = created["campaign_id"]
            adgroup = self._invoke_create(api, "adgroup", self._outgoing(adgroup_body), created, "smart_plus_adgroup_create")
            created["adgroup_id"] = str(adgroup.get("adgroup_id"))
            self._after_create(api, adgroup_body.get("advertiser_id"), "adgroup", created["adgroup_id"], created, checkpoint, on_halt, bodies.get("mode") or "")
        if not created["ad_ids"]:
            self._stop_if_halted(bodies, on_halt, api, created, str((bodies.get("campaign") or {}).get("advertiser_id") or ""))
            ad_body = dict(bodies["ad"])
            ad_body["adgroup_id"] = created["adgroup_id"]
            ad = self._invoke_create(api, "ad", self._outgoing(ad_body), created, "smart_plus_ad_create")
            created["ad_ids"] = ad.get("ad_ids") or ([ad.get("ad_id")] if ad.get("ad_id") else [])
            self._after_create(api, ad_body.get("advertiser_id"), "ad", (created["ad_ids"] or [""])[0], created, checkpoint, on_halt, bodies.get("mode") or "")


class JobManager:
    def __init__(self, store, api_factory: Callable[[], TikTokAPI], start_sweeper: bool = False, mode_of: Callable[[], str] | None = None):
        self.store = store
        self.runner = ItemRunner(api_factory, store, mode_of=mode_of)
        self._lock = threading.Lock()
        self._running: set[int] = set()
        self._sweeper_started = False
        self._allow_sweeper = bool(start_sweeper)
        self._late_guard = threading.Lock()
        self._late_locks: dict[tuple[str, str], threading.Lock] = {}
        self._switching = False
        self._work_depth = 0

    _BUSY_MODE = "Đang có tác vụ đang chạy hoặc request chưa xong. Hãy đợi hoặc dừng các tác vụ trước khi chuyển chế độ."

    def _enter_work(self) -> None:
        with self._lock:
            self._work_depth += 1

    def _leave_work(self) -> None:
        with self._lock:
            self._work_depth = max(0, self._work_depth - 1)

    def _work_in_progress(self) -> bool:
        if self._running or self._work_depth > 0:
            return True
        return bool(self.store and self.store.launch_work_active())

    def try_begin_mode_switch(self) -> str:
        """Rỗng nếu được chuyển. Giữ cờ để không có job mới bắt đầu giữa chừng."""
        with self._lock:
            if self._switching or self._work_in_progress():
                return self._BUSY_MODE
            self._switching = True
            return ""

    def finish_mode_switch(self) -> None:
        with self._lock:
            self._switching = False

    def _inflight_grace(self) -> float:
        return safety_wait("ADFLOW_INFLIGHT_GRACE", 8.0, self.runner._current_mode())

    def _heartbeat_stale(self) -> float:
        return safety_wait("ADFLOW_HEARTBEAT_STALE", 3.0, self.runner._current_mode())

    def _in_progress_wait(self) -> float:
        return self.runner._in_progress_wait()

    def enqueue(self, name: str, spec: dict, items: list[dict], dry_run: bool, template_id: int | None = None, launch_version: str = "", name_version: str = "") -> int:
        job_id = self.store.create_job(name, spec, items, dry_run, template_id, launch_version=launch_version, name_version=name_version)
        if launch_version:
            self.store.touch_launch(launch_version)
        if not dry_run:
            self._remember_guard(job_id, spec, items)
        self.start(job_id)
        return job_id

    def _launch_halted(self) -> bool:
        return self.store.get_setting("launch_halt") == "1"

    def _job_cancelled(self, job_id: int) -> bool:
        return self.store.get_setting(f"job_cancel:{job_id}") == "1"

    def _owner_is_live(self, owner: int) -> bool:
        """Chủ claim còn sống: job phải tồn tại và chưa huỷ. Thiếu dòng job không tính là sống."""
        if not owner:
            return False
        job = self.store.get_job(owner)
        if not job or job.get("status") == "cancelled":
            return False
        return not self._job_cancelled(owner)

    def late_lock(self, version_id: str, advertiser_id: str) -> threading.Lock:
        """Khoá ngắn theo dòng đối soát. Không giữ qua HTTP."""
        key = (str(version_id or ""), str(advertiser_id or ""))
        with self._late_guard:
            lock = self._late_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._late_locks[key] = lock
            return lock

    def start(self, job_id: int) -> bool:
        job = self.store.get_job(job_id)
        if not job:
            return False
        if self._job_cancelled(job_id):
            if job.get("status") == "queued":
                self.store.update_job_status(job_id, "cancelled")
            return False
        if not job.get("dry_run") and self._launch_halted():
            return False
        with self._lock:
            if self._switching or job_id in self._running:
                return False
            self._running.add(job_id)
        thread = threading.Thread(target=self._run_job, args=(job_id,), name=f"adflow-job-{job_id}", daemon=True)
        try:
            thread.start()
        except Exception:
            with self._lock:
                self._running.discard(job_id)
            raise
        return True

    def run_inline(self, job_id: int, *, confirmed: bool = False) -> None:
        """Dùng trong test để không phụ thuộc thread. confirmed ghi nhận cảnh báo đã được xác nhận."""
        if confirmed:
            job = self.store.get_job(job_id) or {}
            if job and not job.get("dry_run"):
                self._remember_guard(job_id, job.get("spec") or {}, job.get("items") or [])
        with self._lock:
            if self._switching:
                return
            self._running.add(job_id)
        self._run_job(job_id)

    def _run_job(self, job_id: int) -> None:
        self._enter_work()
        try:
            job = self.store.get_job(job_id)
            if not job:
                return
            self.store.update_job_status(job_id, "running")
            for item in job["items"]:
                if item["status"] == "success":
                    continue
                if not job["dry_run"]:
                    refusal = self._send_refusal(job, item)
                    if refusal:
                        self.store.update_item(item["id"], "failed", error=refusal)
                        continue
                if self._job_cancelled(job_id) or (not job["dry_run"] and self._launch_halted()):
                    self._park_blocked(job_id)
                    return
                self.store.update_item(item["id"], "running", bump=True, touch_result=False)
                accounts = {row["advertiser_id"]: row for row in self.store.list_accounts()}
                item["bc_id"] = item.get("bc_id") or (accounts.get(item["advertiser_id"]) or {}).get("bc_id") or ""
                version = "" if job["dry_run"] else (self.store.get_setting(f"job_version:{job_id}") or "")
                name_version = version or (self.store.get_setting(f"job_draft:{job_id}") or "")
                adv = str(item.get("advertiser_id") or "")
                if version:
                    state, message = self._reconcile_before_send(item, job["spec"], version, job_id)
                    if state == "error":
                        self.store.update_item(item["id"], "failed", error=message, result=item.get("result"))
                        continue
                    if state == "done":
                        created = ((item.get("result") or {}).get("created")) or {}
                        spec = job.get("spec") or {}
                        if self._launch_halted():
                            self._park_blocked(job_id)
                            return
                        reenable_error = self._reenable_if_open(
                            adv,
                            created,
                            {"mode": spec.get("mode") or "", "campaign": spec.get("campaign") or {}, "adgroup": spec.get("adgroup") or {}, "ad": spec.get("ad") or {}},
                        )
                        if reenable_error:
                            self.store.update_item(item["id"], "failed", error=reenable_error, result=item.get("result"))
                            continue
                        bodies = {"mode": spec.get("mode") or "", "campaign": spec.get("campaign") or {}, "adgroup": spec.get("adgroup") or {}, "ad": spec.get("ad") or {}}
                        if not self._desired_levels_on(adv, created, bodies):
                            self.store.update_item(
                                item["id"],
                                "failed",
                                error="Đã nhận chiến dịch nhưng đang tắt. Đối soát trễ sẽ bật lại.",
                                result=item.get("result"),
                            )
                            continue
                        self.store.update_item(item["id"], "success", error=None, result=item.get("result"))
                        continue
                    gate = self.store.acquire_launch_claim(version, adv, job_id)
                    if gate == "created":
                        claim = self.store.get_launch_claim(version, adv) or {}
                        if int(claim.get("job_id") or 0) == int(job_id):
                            self._hydrate(item, claim)
                            owned = ((item.get("result") or {}).get("created")) or {}
                            if _levels_complete(owned):
                                self.store.update_item(item["id"], "success", error=None, result={"created": owned})
                                continue
                        else:
                            owner = int(claim.get("job_id") or 0)
                            note = f"Đã tạo ở lượt #{owner}."
                            self.store.update_item(
                                item["id"],
                                "success",
                                error=note,
                                result={"created": {
                                    "campaign_id": claim.get("campaign_id") or "",
                                    "adgroup_id": claim.get("adgroup_id") or "",
                                    "ad_ids": [claim["ad_id"]] if claim.get("ad_id") else [],
                                }},
                            )
                            continue
                    if gate == "busy":
                        self.store.update_item(item["id"], "failed", error="Tài khoản đang được tạo ở lượt khác.")
                        continue
                    self._hydrate(item, self.store.get_launch_claim(version, adv))
                def checkpoint(created, item_id=item["id"], version=version, adv=adv, job_id=job_id):
                    current = self.store.get_job(job_id)
                    if not current or current["status"] in ("success", "failed", "partial"):
                        return
                    row = next((it for it in current["items"] if it["id"] == item_id), None)
                    if row and row["status"] in ("success", "failed"):
                        return
                    self.store.update_item(item_id, "running", result={"created": created})
                    if version:
                        self.store.note_launch_ids(version, adv, created, job_id)
                stop_beat = threading.Event()

                def _beat(version=version, adv=adv, job_id=job_id, stop_beat=stop_beat):
                    while not stop_beat.wait(0.3):
                        if version:
                            self.store.touch_inflight(version, adv, job_id)

                result: dict = {"ok": False, "ambiguous": True}
                tracking = bool(version) and not job["dry_run"] and self.store.mark_inflight(version, adv, job_id)
                if tracking:
                    threading.Thread(target=_beat, name=f"adflow-beat-{job_id}", daemon=True).start()
                try:
                    try:
                        result = self.runner.call(
                            item,
                            job["spec"],
                            dry_run=job["dry_run"],
                            on_checkpoint=checkpoint,
                            launch_version=version,
                            name_version=name_version,
                            on_halt=lambda: self._job_cancelled(job_id) or (not job["dry_run"] and self._launch_halted()),
                            owner_job_id=job_id,
                        )
                    except Exception as exc:  # lỗi lập trình không được làm chết cả job
                        result = {"ok": False, "errors": [_redact_token(str(exc), "")], "ambiguous": True}
                    if result.get("halted"):
                        warnings = result.get("disable_warnings") or []
                        self.store.update_item(item["id"], "pending", error="; ".join(warnings) or None, bump=False, touch_result=False)
                        if warnings:
                            self.store.audit("disable_failed", "; ".join(warnings), "system", "")
                        if version:
                            self._settle_cancelled_claim(item, job["spec"], version, result.get("created"), job_id)
                        self._park_blocked(job_id)
                        return
                finally:
                    stop_beat.set()
                    if tracking:
                        # Timeout/mất mạng: request có thể vẫn tới TikTok. Giữ late_until để lượt sau chờ rồi đối soát.
                        release_late = not (result.get("ambiguous") and result.get("code") is None)
                        self.store.clear_inflight(version, adv, job_id, release_late=release_late)
                if version and not result.get("ok") and result.get("ambiguous") and not result.get("reconcile_error"):
                    result = self._recover_ambiguous(
                        item,
                        job["spec"],
                        version,
                        result,
                        checkpoint,
                        job_id=job_id,
                        on_halt=lambda: self._job_cancelled(job_id) or (not job["dry_run"] and self._launch_halted()),
                    )
                    if result.get("halted"):
                        warnings = result.get("disable_warnings") or result.get("warnings") or []
                        self.store.update_item(item["id"], "pending", error="; ".join(warnings) or "Đã huỷ. Không tạo thêm.", bump=False, touch_result=False)
                        if version:
                            self._settle_cancelled_claim(item, job["spec"], version, result.get("created"), job_id)
                        self._park_blocked(job_id)
                        return
                created = _merge_created((item.get("result") or {}).get("created"), result.get("created"))
                if result.get("in_progress") and not result.get("ok"):
                    self.store.update_item(
                        item["id"],
                        "pending",
                        error="TikTok đang xử lý request này. Sẽ đối soát danh sách, không tạo thêm.",
                        result=result,
                    )
                    if version:
                        self.store.record_launch_progress(version, adv, created, "ambiguous", job_id)
                        bodies = self._bodies_for(item, job["spec"], version)
                        self._arm_late(version, adv, job_id, item, bodies, created, arm_enable=1)
                        self.ensure_late_sweeper()
                    continue
                if version and (_real_id(created.get("campaign_id")) or _real_id(created.get("adgroup_id")) or any(_real_id(item) for item in created.get("ad_ids") or [])):
                    reported = created
                    try:
                        confirmed = self.runner.owns(adv, created)
                    except Exception as exc:
                        result = dict(result)
                        self.store.audit("confirm_failed", _reconcile_message(exc), "system", "")
                        # Chỉ "chưa xác nhận" khi campaign, nhóm và quảng cáo đều đã tạo và lần đối soát không báo lỗi.
                        if (result.get("ok") or _levels_complete(reported)) and not result.get("reconcile_error"):
                            result["warning"] = "Đã tạo, chưa xác nhận được với TikTok."
                            result["unconfirmed"] = True
                            result["ok"] = True
                        elif not result.get("reconcile_error"):
                            result["ok"] = False
                            result["reconcile_error"] = _reconcile_message(exc)
                    else:
                        # Id vừa create trong lượt này không bị xoá chỉ vì GET còn trống.
                        note = _unowned_message(reported, confirmed)
                        if note:
                            result = dict(result)
                            result["unconfirmed"] = True
                            warning = "GET chưa thấy id vừa tạo. Giữ id và giao đối soát trễ."
                            result["warnings"] = list(result.get("warnings") or []) + [warning]
                            if version:
                                self._arm_late(version, adv, job_id, item, self._bodies_for(item, job["spec"], version), reported, False)
                                self.ensure_late_sweeper()
                        elif result.get("ok"):
                            created = confirmed
                result = dict(result)
                result["created"] = created
                if result.get("reconcile_error"):
                    self.store.update_item(item["id"], "failed", error=result["reconcile_error"], result=result)
                    outcome = "conflict" if result.get("conflict") else "ambiguous"
                    self.store.record_launch_progress(version, adv, created, outcome, job_id)
                    continue
                if result.get("ok") or (version and _levels_complete(created)):
                    note = "; ".join(result.get("warnings") or [])
                    result = dict(result)
                    if note and not result.get("unconfirmed"):
                        result["warning"] = note
                    elif note and result.get("unconfirmed"):
                        result["warning"] = note + "; Đã tạo, chưa xác nhận được với TikTok."
                    self.store.update_item(item["id"], "success", error=None, result=result)
                    try:
                        self.store.log_change(
                            actor="scheduler",
                            source="bulk_create",
                            mode=effective_mode(),
                            advertiser_id=str(adv),
                            level="campaign",
                            object_id=str(created.get("campaign_id") or ""),
                            field="create",
                            new_value=str(created.get("campaign_id") or ""),
                            outcome="ambiguous" if result.get("unconfirmed") else "success",
                            request_id=str(result.get("request_id") or ""),
                        )
                    except Exception:
                        pass
                    if version:
                        outcome = "ambiguous" if result.get("unconfirmed") else "ok"
                        self.store.record_launch_progress(version, adv, created, outcome, job_id)
                else:
                    message = "; ".join(result.get("errors") or ["Lỗi không rõ"])
                    if _real_id(created.get("campaign_id")) or _real_id(created.get("adgroup_id")) or created.get("ad_ids"):
                        try:
                            notes = self.runner._disable_all(
                                self.runner.api_factory(),
                                adv,
                                created,
                                str((job.get("spec") or {}).get("mode") or ""),
                            )
                        except Exception as exc:
                            notes = [_redact_token(f"Không tắt được phần đã tạo: {exc}", "")]
                        if notes:
                            message = message + "; " + "; ".join(notes)
                        if version:
                            self._arm_late(version, adv, job_id, item, self._bodies_for(item, job["spec"], version), created, False)
                            self.ensure_late_sweeper()
                    note = "; ".join(str(entry) for entry in (result.get("warnings") or []) if str(entry).strip())
                    if note:
                        result = dict(result)
                        result["warning"] = note
                    self.store.update_item(item["id"], "failed", error=message, result=result)
                    if version:
                        outcome = "ambiguous" if result.get("ambiguous") else "rejected"
                        self.store.record_launch_progress(version, adv, created, outcome, job_id)
            fresh = self.store.get_job(job_id)
            statuses = {item["status"] for item in fresh["items"]} if fresh else set()
            if self._job_cancelled(job_id):
                final = "cancelled"
            elif statuses == {"success"}:
                final = "success"
            elif "success" in statuses:
                final = "partial"
            elif statuses == {"failed"}:
                final = "failed"
            elif "pending" in statuses:
                final = "stopped"
            else:
                final = "failed"
            self.store.update_job_status(job_id, final)
        finally:
            with self._lock:
                self._running.discard(job_id)
            self._leave_work()

    def _hydrate(self, item: dict, claim: dict | None) -> None:
        if not claim:
            return
        prior = ((item.get("result") or {}).get("created")) or {}
        extra = {
            "campaign_id": claim.get("campaign_id") or "",
            "adgroup_id": claim.get("adgroup_id") or "",
            "ad_ids": [claim["ad_id"]] if claim.get("ad_id") else [],
        }
        item["result"] = {"created": _merge_created(prior, extra)}

    def _sleep_for_late_request(self, claim: dict) -> None:
        """Request có thể tới TikTok sau timeout hoặc sau khi process chết. Chờ hết cửa sổ đó rồi mới đối soát."""
        if not claim.get("late_until") and not claim.get("heartbeat_at"):
            return
        timeout = request_timeout()
        margin = late_margin()
        late_left = _seconds_until(str(claim.get("late_until") or ""))
        age = _claim_age_seconds({"updated_at": claim.get("heartbeat_at") or ""})
        if late_left is not None:
            remain = max(0.0, late_left)
        elif age is not None:
            remain = max(0.0, timeout + margin - age)
        else:
            remain = timeout + margin
        if remain > 0:
            time.sleep(remain)

    def _wait_for_other_worker(self, version: str, adv: str, job_id: int) -> str:
        """clear: được đối soát rồi tạo. blocked: worker cũ còn sống quá hạn, không được tạo."""
        started = time.time()
        deadline = started
        while True:
            wait_limit = safety_wait("ADFLOW_INFLIGHT_WAIT", 40.0, self.runner._current_mode())
            stale_after = self._heartbeat_stale()
            extended = started + max(0.0, wait_limit)
            if extended > deadline:
                deadline = extended
            claim = self.store.get_launch_claim(version, adv) or {}
            inflight = int(claim.get("inflight_job") or 0)
            age = _claim_age_seconds({"updated_at": claim.get("heartbeat_at") or ""})
            fresh = bool(inflight) and age is not None and age <= stale_after
            if inflight and not (inflight == int(job_id or 0) and fresh):
                if fresh:
                    if time.time() >= deadline:
                        return "blocked"
                    time.sleep(0.05)
                    continue
                self._sleep_for_late_request(claim)
                return "clear"
            late_left = _seconds_until(str(claim.get("late_until") or ""))
            if late_left and late_left > 0:
                time.sleep(late_left)
            return "clear"

    def _reconcile_before_send(self, item: dict, spec: dict, version: str, job_id: int = 0) -> tuple[str, str]:
        """Đối soát claim pending/unknown/partial/failed trước khi gửi create. Lỗi thì dừng."""
        adv = str(item.get("advertiser_id") or "")
        if self._wait_for_other_worker(version, adv, job_id) == "blocked":
            return "error", "Worker cũ vẫn đang chạy. Chưa tạo thêm. Hãy thử lại sau."
        claim = self.store.get_launch_claim(version, adv)
        self._hydrate(item, claim)
        if not claim or claim.get("status") not in ("unknown", "pending", "partial", "failed", "conflict", "created"):
            return "continue", ""
        if claim.get("status") == "created":
            owner = int(claim.get("job_id") or 0)
            cancelled_owner = bool(owner) and self.store.get_setting(f"job_cancel:{owner}") == "1"
            if owner and owner != int(job_id or 0) and not cancelled_owner:
                return "continue", ""
        prior = ((item.get("result") or {}).get("created")) or {}
        merged = prior
        try:
            adopted = self.runner.adopt(item, spec, version, prior=prior)
            merged = _merge_created(prior, adopted)
            owner_cancelled = self.store.get_setting(f"job_cancel:{claim.get('job_id')}") == "1"
            if claim.get("status") in ("pending", "unknown") and not _levels_complete(merged) and (
                claim.get("status") == "pending" or owner_cancelled
            ):
                merged = self._wait_for_inflight(item, spec, version, claim, merged)
            if _levels_complete(merged):
                checked = self.runner.owns(adv, merged)
                note = _unowned_message(merged, checked)
                if note:
                    self.store.force_launch_ids(version, adv, checked, job_id)
                    self.store.record_launch_progress(version, adv, checked, "rejected")
                    return "error", note
                merged = checked
        except Exception as exc:
            outcome = "conflict" if isinstance(exc, ReconcileError) and exc.duplicate else "ambiguous"
            self.store.record_launch_progress(version, adv, merged, outcome)
            return "error", _reconcile_message(exc)
        item["result"] = {"created": merged}
        self.store.note_launch_ids(version, adv, merged)
        self._give_claim_to_live_job(version, adv, job_id)
        if _levels_complete(merged):
            current = self.store.get_launch_claim(version, adv) or {}
            owner_now = int(current.get("job_id") or 0)
            if job_id and owner_now == int(job_id):
                self.store.record_launch_progress(version, adv, merged, "ok", job_id)
            else:
                self.store.record_launch_progress(version, adv, merged, "ok")
            return "done", ""
        return "continue", ""

    def _give_claim_to_live_job(self, version: str, advertiser_id: str, job_id: int) -> None:
        """Lượt đã huỷ không được giữ claim. Chủ mới nhận cả hàng quét trễ."""
        if not job_id:
            return
        claim = self.store.get_launch_claim(version, advertiser_id) or {}
        owner = int(claim.get("job_id") or 0)
        if not owner or owner == int(job_id) or not self._job_cancelled(owner):
            return
        self.store.transfer_claim_owner(version, advertiser_id, int(job_id))
        self.store.handover_late_reconcile(version, advertiser_id, int(job_id))

    def _wait_for_inflight(self, item: dict, spec: dict, version: str, claim: dict, merged: dict) -> dict:
        """Request create có thể còn đang bay. Chờ hết khoảng đó rồi đối soát lần nữa trước khi tạo mới.

        Khi đã biết tuổi claim, chỉ nhìn grace hiện tại trừ tuổi hiện tại. Không cộng thêm
        thời gian đã ngủ, vì tuổi đã tăng trong lúc ngủ.
        """
        slept = 0.0
        while True:
            grace = self._inflight_grace()
            age = _claim_age_seconds(claim)
            if age is None:
                need = max(0.0, grace - slept)
                if need <= 0:
                    break
                step = min(0.05, need)
                time.sleep(step)
                slept += step
                continue
            need = max(0.0, grace - age)
            if need <= 0:
                break
            time.sleep(min(0.05, need))
        adopted = self.runner.adopt(item, spec, version, prior=merged)
        return _merge_created(merged, adopted)

    def _recover_ambiguous(self, item: dict, spec: dict, version: str, result: dict, checkpoint, job_id: int = 0, on_halt=None) -> dict:
        """Sau timeout: chờ hết late_until, đối soát, rồi mới tạo phần còn thiếu. Không tạo khi request cũ còn có thể đang bay."""
        adv = str(item.get("advertiser_id") or "")
        created = _merge_created((item.get("result") or {}).get("created"), result.get("created"))
        if result.get("in_progress"):
            self._arm_late(version, adv, job_id, item, self._bodies_for(item, spec, version), created, arm_enable=0)
            self.ensure_late_sweeper()
            try:
                adopted = self.runner.adopt(item, spec, version, prior=created)
            except Exception as exc:
                result = dict(result)
                result["created"] = created
                result["ok"] = False
                result["reconcile_error"] = _reconcile_message(exc)
                return result
            merged = _merge_created(created, adopted)
            if merged == created or not any(merged.get(key) for key in ("campaign_id", "adgroup_id", "ad_ids")):
                result = dict(result)
                result["created"] = merged
                result["ok"] = False
                result["ambiguous"] = True
                result["in_progress"] = True
                return result
            created = merged
            result = dict(result)
            result["created"] = created
            result["in_progress"] = False
        bodies = self._bodies_for(item, spec, version)
        self._arm_late(version, adv, job_id, item, bodies, created, arm_enable=0)
        self.ensure_late_sweeper()
        claim = self.store.get_launch_claim(version, adv) or {}
        self._sleep_for_late_request(claim)
        halted = bool(on_halt and on_halt())
        try:
            adopted = self.runner.adopt(item, spec, version, prior=created)
        except Exception as exc:
            result = dict(result)
            result["created"] = created
            result["ok"] = False
            result["conflict"] = isinstance(exc, ReconcileError) and exc.duplicate
            result["reconcile_error"] = _reconcile_message(exc)
            return result
        created = _merge_created(created, adopted)
        item["result"] = {"created": created}
        mode = (spec or {}).get("mode") or ""
        if halted:
            warnings = self.runner._disable_all(self.runner.api_factory(), adv, created, mode) if any(created.get(key) for key in ("campaign_id", "adgroup_id", "ad_ids")) else []
            self._arm_late(version, adv, job_id, item, bodies, created, arm_enable=0)
            self.reconcile_late()
            return {
                "ok": False,
                "halted": True,
                "created": created,
                "errors": ["Đã huỷ hoặc đang dừng khẩn cấp. Không tạo thêm."],
                "disable_warnings": warnings,
                "warnings": warnings,
            }
        bodies = self._bodies_for(item, spec, version)
        warnings = self.runner._sweep_extras(self.runner.api_factory(), adv, bodies, created)
        if _levels_complete(created):
            return {"ok": True, "created": created, "errors": [], "warnings": warnings}
        job = self.store.get_job(job_id) if job_id else None
        if job and not job.get("dry_run"):
            refusal = self._send_refusal(job, item)
            if refusal:
                return {"ok": False, "errors": [refusal], "created": created}
        owner = _claim_owner.set((version, int(job_id or 0)))
        deferred = _defer_enable.set(True)
        try:
            follow = self.runner.call(
                item,
                spec,
                dry_run=False,
                on_checkpoint=checkpoint,
                launch_version=version,
                on_halt=on_halt,
                owner_job_id=job_id,
            )
        finally:
            _claim_owner.reset(owner)
            _defer_enable.reset(deferred)
        created = _merge_created(created, follow.get("created"))
        if not follow.get("halted"):
            try:
                created = _merge_created(created, self.runner.adopt(item, spec, version, prior=created))
            except Exception as exc:
                follow = dict(follow)
                follow["created"] = created
                follow["ok"] = False
                follow["reconcile_error"] = _reconcile_message(exc)
                return follow
        item["result"] = {"created": created}
        self._arm_late(version, adv, job_id, item, bodies, created, arm_enable=0 if follow.get("halted") else 1)
        self.reconcile_late()
        if follow.get("halted"):
            return follow
        warnings = warnings + self.runner._sweep_extras(self.runner.api_factory(), adv, bodies, created)
        if follow.get("ok") or _levels_complete(created):
            return {"ok": True, "created": created, "errors": [], "warnings": warnings}
        if follow.get("ambiguous"):
            return {**follow, "ok": False, "created": created, "warnings": warnings}
        follow = dict(follow)
        follow["created"] = created
        follow["ok"] = False
        follow["warnings"] = warnings
        return follow

    def _arm_late(self, version: str, advertiser_id: str, job_id: int, item: dict, bodies: dict, created: dict, arm_enable: bool) -> None:
        window = _late_window()
        index = (item.get("overrides") or {}).get("_item_index", 0)
        self.store.schedule_late_reconcile(
            version,
            advertiser_id,
            job_id,
            int(index or 0),
            str((bodies or {}).get("mode") or ""),
            bodies or {},
            created or {},
            arm_enable,
            window,
        )

    def ensure_late_sweeper(self) -> None:
        if not getattr(self, "_allow_sweeper", False) or getattr(self, "_sweeper_started", False):
            return
        self._sweeper_started = True
        threading.Thread(target=self._late_loop, name="adflow-late", daemon=True).start()

    def _late_loop(self) -> None:
        while True:
            time.sleep(min(5.0, _sweep_delay({})))
            try:
                with self._lock:
                    if self._switching:
                        continue
                    self._work_depth += 1
                try:
                    self._reconcile_late_rows()
                    self.store.finalize_succeeded_claims()
                finally:
                    self._leave_work()
            except Exception:
                continue

    def reconcile_late(self) -> None:
        """Quét request tới sau late_until. Giữ object của chủ claim còn sống. Hết cửa sổ dày thì quét đuôi."""
        with self._lock:
            if self._switching:
                return
            self._work_depth += 1
        try:
            self._reconcile_late_rows()
        finally:
            self._leave_work()

    def _reconcile_late_rows(self) -> None:
        for row in self.store.due_late_reconcile():
            try:
                version = str(row.get("version_id") or "")
                adv = str(row.get("advertiser_id") or "")
                expired = bool(row.get("expired"))
                phase = row.get("phase") or "dense"
                scan_failed, arm = self._reconcile_one(row, final=expired and phase == "tail")
                if expired and phase != "tail":
                    if arm:
                        self._mark_enable_stuck(int(row.get("job_id") or 0), adv, "Hết cửa sổ đối soát dày mà chiến dịch vẫn tắt.")
                        self.store.audit("late_enable_failed", f"{adv}: còn arm sau cửa sổ dày", "system", "")
                    fresh = self.store.get_late_reconcile(version, adv) or row
                    self.store.extend_late_tail(version, adv, _late_tail(), _sweep_delay({**fresh, "phase": "tail"}))
                elif expired and phase == "tail":
                    self.store.delete_late_reconcile(version, adv)
                else:
                    if scan_failed:
                        fails = self.store.bump_scan_fails(version, adv)
                        self.store.schedule_late_next(version, adv, _error_delay(fails), bump=False)
                    else:
                        self.store.clear_scan_fails(version, adv)
                        self.store.schedule_late_next(version, adv, _sweep_delay(row), bump=True)
            except Exception:
                continue

    def _reconcile_one(self, row: dict, final: bool = False) -> tuple[bool, bool]:
        version = str(row.get("version_id") or "")
        adv = str(row.get("advertiser_id") or "")
        bodies = row.get("bodies") or {}
        claim = self.store.get_launch_claim(version, adv) or {}
        owner = int(claim.get("job_id") or 0)
        row_job = int(row.get("job_id") or 0)
        protect = bool(int((self.store.get_late_reconcile(version, adv) or row).get("protect_claim") or 0))
        live_owner = self._owner_is_live(owner)
        if live_owner and owner != row_job:
            self.store.handover_late_reconcile(version, adv, owner)
            row_job = owner
            protect = True
        # protect chỉ chặn lượt đã huỷ. /stopall vẫn tắt mọi object, kể cả claim vừa bật lại.
        disable_all = self._launch_halted() or ((not protect) and bool(row_job and self._job_cancelled(row_job)))
        row_created = row.get("created") or {}
        if live_owner:
            created = {
                "campaign_id": str(claim.get("campaign_id") or row_created.get("campaign_id") or ""),
                "adgroup_id": str(claim.get("adgroup_id") or row_created.get("adgroup_id") or ""),
                "ad_ids": [claim["ad_id"]] if claim.get("ad_id") else list(row_created.get("ad_ids") or []),
            }
        else:
            created = _merge_created(row_created, {
                "campaign_id": claim.get("campaign_id") or "",
                "adgroup_id": claim.get("adgroup_id") or "",
                "ad_ids": [claim["ad_id"]] if claim.get("ad_id") else [],
            })
        started_halted = self._launch_halted()
        if started_halted:
            disable_all = True
        def _fresh_disable_all() -> bool:
            with self.late_lock(version, adv):
                fresh = self.store.get_late_reconcile(version, adv) or {}
                protected = bool(int(fresh.get("protect_claim") or 0))
                if self._launch_halted():
                    return True
                job_id = int(fresh.get("job_id") or row_job or 0)
                return (not protected) and bool(job_id and self._job_cancelled(job_id))

        notes, still_live = self.runner._disable_marked(
            self.runner.api_factory(),
            adv,
            bodies,
            created,
            disable_all=disable_all,
            guard=self._skip_live_claim(version, adv),
            refresh_disable_all=_fresh_disable_all,
        )
        if self._launch_halted():
            # /stopall có thể vào sau lần quét. Tắt nốt object ENABLE, không bật lại trong tick này.
            disable_all = True
            if not started_halted:
                more, still_live = self.runner._disable_marked(
                    self.runner.api_factory(), adv, bodies, created, disable_all=True, guard=self._skip_live_claim(version, adv)
                )
                notes.extend(more)
        else:
            notes, still_live = self._restore_live_claim(version, adv, bodies, notes, still_live)
        scan_failed = any(note.startswith("Không quét") for note in notes)
        changed = [note for note in notes if note.startswith("Đã tắt")]
        if changed:
            self.store.audit("late_duplicate_disabled", "; ".join(changed), "system", "")
        fault = notes[0] if scan_failed else ""
        if scan_failed and fault != (row.get("last_fault") or ""):
            self.store.audit("sweep_failed", f"{adv}: {fault}", "system", "")
        stored_arm = bool(int(row.get("arm_enable") or 0))
        if scan_failed:
            arm = stored_arm
        else:
            if self._launch_halted():
                disable_all = True
            arm = stored_arm and not disable_all
            if arm and not still_live and not self._launch_halted():
                err = self._reenable_if_open(adv, created, bodies)
                if err:
                    arm = True
                    if self._launch_halted() or "Không tắt" in str(err):
                        self.store.mark_late_due(version, adv)
                    if final and not self._launch_halted():
                        self._mark_enable_stuck(row_job or owner, adv, err)
                        self.store.audit("late_enable_failed", f"{adv}: {err}", "system", "")
                elif self._desired_levels_on(adv, created, bodies):
                    arm = False
                    self._align_settled_claim(version, adv, created)
                    self._audit_late_enable(adv, created)
                else:
                    arm = True
            elif final and stored_arm and not disable_all and still_live:
                self._mark_enable_stuck(row_job or owner, adv, "Hết cửa sổ đối soát trễ mà vẫn còn bản trùng đang bật.")
                self.store.audit("late_enable_failed", f"{adv}: còn bản trùng", "system", "")
            elif not disable_all and not still_live and claim.get("status") != "created" and self._desired_levels_on(adv, created, bodies):
                self._align_settled_claim(version, adv, created)
        if self._launch_halted():
            disable_all = True
            more, still_live = self.runner._disable_marked(
                self.runner.api_factory(), adv, bodies, created, disable_all=True, guard=self._skip_live_claim(version, adv)
            )
            if more:
                notes.extend(more)
                if any("Không tắt" in note for note in more):
                    arm = True
                    self.store.mark_late_due(version, adv)
                    self.store.audit("late_enable_failed", f"{adv}: " + "; ".join(more), "system", "")
        with self.late_lock(version, adv):
            fresh = self.store.get_late_reconcile(version, adv) or {}
            # Chỉ giữ arm nếu reenable bật nó sau khi tick này đã đọc 0. Tick tự hoàn thành vẫn được tắt arm.
            if int(fresh.get("arm_enable") or 0) and not stored_arm:
                arm = True
            if int(fresh.get("job_id") or 0) not in (0, int(row.get("job_id") or 0)):
                created = fresh.get("created") or created
            self.store.set_late_reconcile_state(version, adv, created, arm, fault)
        done_job = int(fresh.get("job_id") or row.get("job_id") or 0)
        if done_job and not arm and self.store.get_setting(f"reenable_state:{done_job}") == "pending":
            self.store.set_setting(f"reenable_state:{done_job}", "done")
        return scan_failed, arm

    def _audit_late_enable(self, advertiser_id: str, created: dict) -> None:
        parts = []
        if created.get("campaign_id"):
            parts.append(f"campaign {created['campaign_id']}")
        if created.get("adgroup_id"):
            parts.append(f"adgroup {created['adgroup_id']}")
        ads = [str(item) for item in (created.get("ad_ids") or []) if item]
        if ads:
            parts.append("ad " + ",".join(ads))
        if parts:
            self.store.audit("late_enable", f"{advertiser_id} " + " ".join(parts), "system", "")

    def _restore_live_claim(self, version: str, advertiser_id: str, bodies: dict, notes: list[str], still_live: bool) -> tuple[list[str], bool]:
        """Nếu lệnh tắt vừa trúng object của lượt đang sống, bật lại ngay trong tick này."""
        if self._launch_halted():
            return notes, still_live
        claim = self.store.get_launch_claim(version, advertiser_id) or {}
        owner = int(claim.get("job_id") or 0)
        if not self._owner_is_live(owner):
            return notes, still_live
        owned = {
            ("campaign", str(claim.get("campaign_id") or "")),
            ("adgroup", str(claim.get("adgroup_id") or "")),
            ("ad", str(claim.get("ad_id") or "")),
        }
        mode = "smart_plus" if is_smart_plus_campaign(None, bodies.get("mode") or "") else (bodies.get("mode") or "")
        api = self.runner.api_factory()
        kept: list[str] = []
        for note in notes:
            parts = note.split()
            if note.startswith("Đã tắt ") and len(parts) >= 4 and (parts[2], parts[3]) in owned and parts[3]:
                err = self._guarded_enable(advertiser_id, parts[2], parts[3], mode, api)
                if err:
                    kept.append(note)
                    still_live = True
                continue
            kept.append(note)
        return kept, still_live

    def _skip_live_claim(self, version: str, advertiser_id: str):
        """Đọc lại chủ claim ngay trước khi tắt. Object của lượt đang sống không bị tắt."""

        def guard(kind: str, object_id: str) -> bool:
            if self._launch_halted():
                return False
            claim = self.store.get_launch_claim(version, advertiser_id) or {}
            owner = int(claim.get("job_id") or 0)
            if not self._owner_is_live(owner):
                return False
            id_field = {"campaign": "campaign_id", "adgroup": "adgroup_id", "ad": "ad_id"}.get(kind, "")
            if str(claim.get("status") or "") == "pending" and not str(claim.get(id_field) or ""):
                return True
            if kind == "campaign" and str(claim.get("campaign_id") or "") == object_id:
                return True
            if kind == "adgroup" and str(claim.get("adgroup_id") or "") == object_id:
                return True
            if kind == "ad" and str(claim.get("ad_id") or "") == object_id:
                return True
            return False

        return guard

    def _desired_levels_on(self, advertiser_id: str, created: dict, bodies: dict) -> bool:
        """Mọi cấp mẫu chọn ENABLE phải đang ENABLE. GET lỗi thì coi như chưa chắc."""
        api = self.runner.api_factory()
        try:
            campaigns = {str(row.get("campaign_id")): row for row in (api.campaign_get(advertiser_id).get("list") or [])}
            groups = {str(row.get("adgroup_id")): row for row in (api.adgroup_get(advertiser_id).get("list") or [])}
            ads = {str(row.get("ad_id")): row for row in (api.ad_get(advertiser_id).get("list") or [])}
        except TikTokError:
            return False
        wanted = []
        if self.runner._level_desired(bodies, "campaign") == "ENABLE":
            wanted.append(campaigns.get(str(created.get("campaign_id") or "")))
        if self.runner._level_desired(bodies, "adgroup") == "ENABLE":
            wanted.append(groups.get(str(created.get("adgroup_id") or "")))
        if self.runner._level_desired(bodies, "ad") == "ENABLE":
            for ad_id in created.get("ad_ids") or []:
                wanted.append(ads.get(str(ad_id)))
        if not wanted:
            return True
        return all(row and _op(row) == "ENABLE" for row in wanted)

    def _mark_enable_stuck(self, job_id: int, advertiser_id: str, message: str) -> None:
        job = self.store.get_job(int(job_id or 0))
        if not job:
            return
        note = f"Chưa bật được sau đối soát trễ. {message}"
        for item in job["items"]:
            if str(item["advertiser_id"]) == str(advertiser_id):
                self.store.update_item(item["id"], "failed", error=note, result=item.get("result"))
        fresh = self.store.get_job(job["id"]) or job
        statuses = {item["status"] for item in fresh["items"]}
        if statuses == {"failed"}:
            self.store.update_job_status(job["id"], "failed")
        elif "failed" in statuses:
            self.store.update_job_status(job["id"], "partial")

    def _align_settled_claim(self, version: str, advertiser_id: str, created: dict) -> None:
        """Chỉ chốt created và success khi caller đã kiểm tra cấp ENABLE đang bật. Không gán cho lượt đã huỷ."""
        if not _levels_complete(created):
            return
        claim = self.store.get_launch_claim(version, advertiser_id) or {}
        owner = int(claim.get("job_id") or 0)
        if not owner or self._job_cancelled(owner):
            return
        if claim.get("status") in ("unknown", "partial", "pending", "failed", ""):
            self.store.record_launch_progress(version, advertiser_id, created, "ok", owner)
        job = self.store.get_job(owner)
        if not job:
            return
        for item in job["items"]:
            if str(item["advertiser_id"]) != str(advertiser_id):
                continue
            if item["status"] == "failed" and (
                "Không đối soát" in (item.get("error") or "") or "đang tắt" in (item.get("error") or "")
            ):
                self.store.update_item(item["id"], "success", error=None, result={"created": created})
        fresh = self.store.get_job(job["id"]) or job
        if {item["status"] for item in fresh["items"]} == {"success"} and fresh["status"] in ("failed", "partial"):
            self.store.update_job_status(job["id"], "success")

    def _bodies_for(self, item: dict, spec: dict, version: str) -> dict:
        merged = self.runner._name_spec(builder.merge(self.runner._account_spec(spec, item), self.runner._money_safe_overrides(item)), item)
        index = (item.get("overrides") or {}).get("_item_index", 0)
        advertiser_id = str(item.get("advertiser_id") or "")
        run_key = f"{version}:{advertiser_id}:{index}"
        return _stamp_bodies(
            builder.payloads(advertiser_id, merged, bc_id=item.get("bc_id") or "", run_key=run_key),
            version,
            advertiser_id,
            index,
        )

    def _guard_fingerprint(self, verdicts, items=None) -> str:
        payload = []
        for index, verdict in enumerate(verdicts):
            item = (items or [None])[index] if items else {}
            overrides = (item or {}).get("overrides") or {}
            payload.append(
                {
                    "advertiser_id": str((item or {}).get("advertiser_id") or ""),
                    "index": overrides.get("_item_index", index),
                    "status": verdict.status,
                    "reasons": list(verdict.reasons),
                }
            )
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)

    def _remember_guard(self, job_id: int, spec: dict, items: list[dict]) -> None:
        import guard

        verdicts = guard.verdicts_for_launch(self.store, spec or {}, items)
        self.store.set_setting(f"guard_confirmed:{job_id}", "1")
        self.store.set_setting(f"guard_verdict:{job_id}", self._guard_fingerprint(verdicts, items))

    def _gate(self, verdicts, *, confirmed: bool = False) -> str:
        """Mọi verdict, kể cả ok và danh sách rỗng, đều đi qua cổng. Công tắc Live nằm trong cổng."""
        import guard

        return guard.authorize_money_write(verdicts or [], confirmed=confirmed, store=self.store)

    def _live_lock_key(self, advertiser_id: str, kind: str, object_id: str) -> str:
        return f"live_write_locked:{advertiser_id}:{kind}:{object_id}"

    def _clear_live_lock_note(self, advertiser_id: str, kind: str, object_id: str) -> None:
        self.store.set_setting(self._live_lock_key(advertiser_id, kind, object_id), "0")

    def _live_lock_note(self, advertiser_id: str, kind: str, object_id: str, message: str) -> None:
        from appconfig import effective_mode

        key = self._live_lock_key(advertiser_id, kind, object_id)
        if self.store.get_setting(key) == "1":
            return
        self.store.set_setting(key, "1")
        self.store.audit("live_write_locked", f"{advertiser_id} {kind} {object_id}: bỏ qua ENABLE", "system", "")
        self.store.log_change(
            actor="system",
            source="late",
            mode=effective_mode(),
            advertiser_id=advertiser_id,
            level=kind if kind in ("campaign", "adgroup", "ad") else "campaign",
            object_id=object_id,
            field="operation_status",
            old_value="DISABLE",
            new_value="ENABLE",
            outcome="blocked",
            guard_reasons=message,
        )

    def _guarded_enable(self, advertiser_id: str, kind: str, object_id: str, mode: str, api=None) -> str:
        locked = self._gate([])
        if locked:
            self._live_lock_note(advertiser_id, kind, object_id, locked)
            return locked
        self._clear_live_lock_note(advertiser_id, kind, object_id)
        api = api or self.runner.api_factory()
        return self.runner._set_operation(api, advertiser_id, kind, object_id, "ENABLE", mode) or ""

    def _reenable_if_open(self, advertiser_id: str, created: dict, bodies: dict) -> str:
        """Bật lại object của lượt sống. Khoá Live thì giữ arm, không gọi ENABLE."""
        locked = self._gate([])
        campaign_id = str((created or {}).get("campaign_id") or "")
        if locked:
            self._live_lock_note(advertiser_id, "campaign", campaign_id, locked)
            return locked
        self._clear_live_lock_note(advertiser_id, "campaign", campaign_id)
        return self.runner._reenable_parents(self.runner.api_factory(), advertiser_id, created, bodies) or ""

    def _send_refusal(self, job: dict, item: dict) -> str:
        """Quyết định nằm ở money_gateway.evaluate. Hàm này chỉ giữ chỗ gọi trước runner."""
        import money_gateway

        return money_gateway.evaluate(money_gateway.Intent(store=self.store, kind="create", job=job, item=item, source="bulk_create"))

    def _resume_decision(self, job: dict, *, user_confirmed: bool) -> str:
        """Rỗng nếu được chạy tiếp. Quyết định và bản xác nhận nằm ở cổng."""
        import money_gateway

        return money_gateway.evaluate_resume(self.store, job, user_confirmed=user_confirmed)

    def _money_refusal(self, job: dict, targets: list[dict], confirmed: bool) -> tuple[str, list[dict]]:
        import guard

        if job.get("dry_run"):
            return "", targets
        import money_gateway

        verdicts = guard.verdicts_for_launch(self.store, job.get("spec") or {}, targets)
        kept = [item for item, verdict in zip(targets, verdicts) if verdict.status != "block"]
        warns = [(item, verdict) for item, verdict in zip(targets, verdicts) if verdict.status == "warn"]
        covered = bool(confirmed) or all(money_gateway.confirmation_covers(self.store, job, item, verdict) for item, verdict in warns)
        refusal = guard.authorize_money_write(
            [verdict for verdict in verdicts if verdict.status != "block"],
            confirmed=covered,
            store=self.store,
        )
        if not kept and any(verdict.status == "block" for verdict in verdicts):
            return guard.authorize_money_write(verdicts, confirmed=False, store=self.store) or "Budget Guard chặn.", []
        return refusal, kept

    def _drop_stale_pixel_events(self, spec: dict, items: list[dict]) -> tuple[list[dict], str]:
        """Bỏ dòng mà pixel hiện tại không còn bắn được event đã lưu. Không gửi."""
        if not self.store:
            return items, ""
        try:
            pixels = self.store.list_pixels()
        except Exception:
            return [], "Không đọc được danh sách pixel. Đồng bộ lại rồi thử."
        accounts = {str(row.get("advertiser_id")): row for row in self.store.list_accounts()}
        kept = []
        notes = []
        for item in items:
            advertiser_id = str(item.get("advertiser_id") or "")
            account = accounts.get(advertiser_id) or {"advertiser_id": advertiser_id, "currency": ""}
            overrides = item.get("overrides") or {}
            _pixel, event_error = builder.resolve_pixel_event(
                spec,
                account,
                pixels,
                str(overrides.get("pixel_id") or ""),
                str(overrides.get("optimization_event") or ""),
            )
            if event_error:
                notes.append(f"{account.get('name') or advertiser_id}: {event_error}")
            else:
                kept.append(item)
        message = "; ".join(notes[:8])
        if notes and kept:
            try:
                from flask import flash, has_request_context

                if has_request_context():
                    flash("Bỏ qua: " + message)
            except Exception:
                pass
        return kept, message

    def retry_failed(self, job_id: int, item_id: int | None = None, confirmed: bool = False) -> str:
        job = self.store.get_job(job_id)
        if not job:
            return ""
        targets = job["items"]
        if item_id:
            targets = [item for item in targets if item["id"] == item_id]
        terminal = job["status"] not in ("queued", "running")
        item_ids = [
            item["id"]
            for item in targets
            if item["status"] == "failed"
            or (item["status"] == "success" and (item.get("result") or {}).get("unconfirmed"))
            or (terminal and item["status"] == "pending")
        ]
        targets = [item for item in targets if item["id"] in item_ids]
        targets, pixel_error = self._drop_stale_pixel_events(job.get("spec") or {}, targets)
        if not targets and pixel_error:
            return pixel_error
        if not job["dry_run"] and self._launch_halted():
            return ""
        refusal, kept = self._money_refusal(job, targets, confirmed)
        if refusal:
            return refusal
        item_ids = [item["id"] for item in kept]
        if not self.store.requeue_for_retry(job_id, item_ids):
            return ""
        self.store.set_setting(f"job_cancel:{job_id}", "0")
        self.start(job_id)
        return ""

    def resume_stuck(self, job_id: int, confirmed: bool = False) -> bool:
        job = self.store.get_job(job_id)
        if not job or job["status"] in ("queued", "running"):
            return False
        if self._job_cancelled(job_id):
            return False
        if not job["dry_run"] and self._launch_halted():
            return False
        pending = [item for item in job["items"] if item["status"] == "pending"]
        pending, pixel_error = self._drop_stale_pixel_events(job.get("spec") or {}, pending)
        if not pending and pixel_error:
            return False
        if self._resume_decision(job, user_confirmed=confirmed):
            return False
        refusal, kept = self._money_refusal(job, pending, confirmed)
        if refusal:
            return False
        item_ids = [item["id"] for item in kept]
        if not self.store.requeue_for_retry(job_id, item_ids):
            return False
        self.start(job_id)
        return True

    def resume_incomplete(self) -> None:
        # Tiến trình chết giữa _stop_all để cờ này kẹt và chặn chuyển chế độ mãi.
        self.store.set_setting("stop_all_active", "")
        self.store.finalize_succeeded_claims()
        self.ensure_late_sweeper()
        self.reconcile_late()
        self.store.interrupt_running()
        for row in self.store.unfinished_jobs():
            job = self.store.get_job(int(row["id"]))
            if job and not job.get("dry_run"):
                if self._resume_decision(job, user_confirmed=False):
                    continue
            self.start(int(row["id"]))

    def resume_after_halt(self, confirmed: bool = False) -> None:
        """Sau khi quản trị bỏ chặn. Không đụng job đang chạy và không chạy lại lượt đã huỷ."""
        if self._launch_halted():
            return
        for row in self.store.unfinished_jobs():
            job_id = int(row["id"])
            if self._job_cancelled(job_id):
                continue
            job = self.store.get_job(job_id)
            if not job or job.get("dry_run"):
                continue
            if self._resume_decision(job, user_confirmed=confirmed):
                continue
            if job["status"] == "stopped":
                self.store.update_job_status(job_id, "queued")
            self.start(job_id)

    def _settle_cancelled_claim(self, item: dict, spec: dict, version: str, created: dict | None, job_id: int = 0) -> None:
        """Worker đã dừng. Chỉ đánh failed khi đối soát không thấy object nào. Không ghi đè claim của job khác."""
        adv = str(item.get("advertiser_id") or "")
        prior = created or {}
        owner = job_id or None
        try:
            adopted = self.runner.adopt(item, spec, version, prior=prior)
            merged = _merge_created(prior, adopted)
        except Exception:
            self.store.record_launch_progress(version, adv, prior, "ambiguous", owner)
            return
        self.store.record_launch_progress(version, adv, merged, "rejected", owner)

    def _park_blocked(self, job_id: int) -> None:
        cancelled = self._job_cancelled(job_id)
        self.store.update_job_status(job_id, "cancelled" if cancelled else "stopped")
