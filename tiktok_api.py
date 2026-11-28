"""Client TikTok Marketing API v1.3. Header Access-Token. Không ghi token ra log."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import math
import os
import mimetypes
import socket
import threading
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from appconfig import effective_mode, env, note_number, normalize_mode, release_build, safety_wait

# Daily và dynamic daily dùng scheduled_budget (hiệu lực ~00:00 giờ TK). Lifetime dùng budget.
DAILY_BUDGET_MODES = {
    "BUDGET_MODE_DAY",
    "BUDGET_MODE_DYNAMIC_DAILY_BUDGET",
    "BUDGET_MODE_DYNAMIC_DAILY",
}


def adgroup_budget_body(budget_mode: str, rows: list[dict]) -> dict:
    """Một mảng, đúng mode. `rows` là {adgroup_id, budget}."""
    if str(budget_mode or "") in DAILY_BUDGET_MODES:
        return {
            "scheduled_budget": [
                {"adgroup_id": str(row["adgroup_id"]), "scheduled_budget": row["budget"]} for row in rows
            ]
        }
    return {"budget": [{"adgroup_id": str(row["adgroup_id"]), "budget": row["budget"]} for row in rows]}


class _SameHostRedirect(urllib.request.HTTPRedirectHandler):
    """Chỉ theo redirect cùng host và cổng. Không gửi Access-Token sang host khác."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old = urllib.parse.urlsplit(req.full_url)
        new = urllib.parse.urlsplit(newurl)
        old_host = (old.hostname or "").lower().rstrip(".")
        new_host = (new.hostname or "").lower().rstrip(".")
        old_scheme = (old.scheme or "").lower()
        new_scheme = (new.scheme or "").lower()
        old_port = old.port or (443 if old_scheme == "https" else 80)
        new_port = new.port or (443 if new_scheme == "https" else 80)
        if old_scheme == "https" and new_scheme != "https":
            raise urllib.error.HTTPError(req.full_url, code, "https downgrade refused", headers, fp)
        if old_scheme != new_scheme or old_host != new_host or old_port != new_port:
            raise urllib.error.HTTPError(req.full_url, code, "cross-host redirect refused", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


urllib.request.install_opener(urllib.request.build_opener(_SameHostRedirect))

_POSTER_SUFFIXES = (
    "tiktokcdn.com",
    "tiktokcdn-us.com",
    "tiktok.com",
    "ibytedtos.com",
    "byteimg.com",
    "muscdn.com",
    "tiktokv.com",
)


def _bad_ip(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def _cdn_host(host: str) -> bool:
    return any(host == suffix or host.endswith("." + suffix) for suffix in _POSTER_SUFFIXES)


def _public_resolution(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return False
    addresses = [item[4][0] for item in infos]
    if not addresses:
        return False
    return not any(_bad_ip(address) for address in addresses)


def poster_url_allowed(url: str, *, mode: str = "") -> bool:
    """Chỉ https CDN TikTok. example.test chỉ khi mode là mock. Từ chối IP nội bộ."""
    parsed = urllib.parse.urlsplit((url or "").strip())
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme != "https" or not host or parsed.username or parsed.password:
        return False
    if _bad_ip(host):
        return False
    if mode == "mock" and (host == "example.test" or host.endswith(".example.test")):
        return True
    if not _cdn_host(host):
        return False
    return _public_resolution(host)


class TikTokError(Exception):
    def __init__(self, message: str, code: int | None = None, request_id: str = "", ambiguous: bool = False, in_progress: bool = False):
        super().__init__(message)
        self.code = code
        self.request_id = request_id
        self.ambiguous = ambiguous
        self.in_progress = in_progress


class TikTokPartial(TikTokError):
    """Mã 20001: một phần id đã đổi. data là phần data của phản hồi, không phải thất bại chắc."""

    def __init__(self, message: str, data: dict | None = None, request_id: str = ""):
        super().__init__(message, code=20001, request_id=request_id, ambiguous=True)
        self.data = data or {}
        self.partial = True


def status_confirmed(kind: str, data: dict | None, object_id: str) -> bool | None:
    """None khi phản hồi không có danh sách id (caller cũ). False khi danh sách có mà thiếu id đã gửi."""
    payload = data if isinstance(data, dict) else {}
    if kind == "campaign":
        present = "campaign_ids" in payload or "campaign_list" in payload
    elif kind == "adgroup":
        present = "adgroup_ids" in payload or "error_list" in payload
    else:
        present = "ad_ids" in payload or "smart_plus_ad_ids" in payload
    if not present:
        return None
    return str(object_id) in set(confirmed_ids(kind, payload))


def confirmed_ids(kind: str, data: dict | None) -> list[str]:
    """Id TikTok xác nhận trong phản hồi status/update. Thiếu id đã gửi thì chưa chắc."""
    payload = data if isinstance(data, dict) else {}
    if kind == "campaign":
        raw = payload.get("campaign_ids")
        if isinstance(raw, list):
            return [str(item) for item in raw if str(item)]
        listed = payload.get("campaign_list") or []
        return [str(row.get("campaign_id")) for row in listed if isinstance(row, dict) and row.get("campaign_id")]
    if kind == "adgroup":
        raw = payload.get("adgroup_ids")
        return [str(item) for item in raw if str(item)] if isinstance(raw, list) else []
    raw = payload.get("ad_ids")
    if not isinstance(raw, list):
        raw = payload.get("smart_plus_ad_ids") or []
    return [str(item) for item in raw if str(item)] if isinstance(raw, list) else []


def effective_budget(row: dict | None) -> float | None:
    """Ngày: scheduled_budget > 0 mới là số đang chờ. 0 nghĩa là chưa đặt, dùng budget hiện tại."""
    row = row or {}
    mode = str(row.get("budget_mode") or "")
    if mode in DAILY_BUDGET_MODES:
        try:
            scheduled = float(row.get("scheduled_budget"))
        except (TypeError, ValueError):
            scheduled = 0.0
        if scheduled > 0:
            return scheduled
    try:
        return float(row.get("budget"))
    except (TypeError, ValueError):
        return None


def file_upload_id(data, field: str) -> str:
    """Đọc id từ phản hồi /file/. Video v1.3 là list một phần tử; ảnh là dict. Cả hai đều được nhận."""
    label = field if field in ("video_id", "image_id") else "id"
    record = data
    if isinstance(data, list):
        if not data:
            raise TikTokError(f"TikTok trả danh sách rỗng, không có {label}.")
        record = data[0]
    if not isinstance(record, dict):
        raise TikTokError("TikTok trả dữ liệu tải lên không đúng định dạng.")
    value = str(record.get(field) or "").strip()
    if not value:
        raise TikTokError(f"TikTok không trả {label}.")
    return value


def _image_upload_deprecated(exc: TikTokError) -> bool:
    """51004 trên /file/image/ad/upload/ bảo dùng BindImagesToOwner. Không có path HTTP đó."""
    if str(getattr(exc, "code", "") or "") == "51004":
        return True
    return "bindimagestoowner" in str(exc).lower()


def in_progress_create(message: str, code) -> bool:
    """40002 'already in progress' nghĩa là request_id này đã được nhận. Không có id trả về."""
    if str(code) != "40002":
        return False
    text = (message or "").lower()
    return "already in progress" in text


def _qps_default(mode: str = "") -> float:
    selected = normalize_mode(mode, "mock") if (mode or "").strip() else effective_mode()
    if selected == "sandbox":
        return 1.0
    return 0.0


def _qps_limit(mode: str = "") -> float:
    default = _qps_default(mode)
    raw = (env("ADFLOW_QPS", "") or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        note_number("ADFLOW_QPS", f"Bỏ qua ADFLOW_QPS không hợp lệ, dùng {default:g}.")
        return default
    if not math.isfinite(value) or value <= 0:
        note_number("ADFLOW_QPS", f"Bỏ qua ADFLOW_QPS không hợp lệ, dùng {default:g}.")
        return default
    if default > 0 and value < default:
        note_number("ADFLOW_QPS", f"Chỉnh ADFLOW_QPS về {default:g}.")
        return default
    if value > 50:
        note_number("ADFLOW_QPS", "Chỉnh ADFLOW_QPS về 50.")
        return 50.0
    return value


def _qps_backoff(attempt: int) -> float:
    default = min(8.0, float(2 ** max(0, attempt - 1)))
    raw = (env("ADFLOW_QPS_BACKOFF", "") or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        note_number("ADFLOW_QPS_BACKOFF", f"Bỏ qua ADFLOW_QPS_BACKOFF không hợp lệ, dùng {default:g}.")
        return default
    if not math.isfinite(value) or value < 0:
        note_number("ADFLOW_QPS_BACKOFF", f"Bỏ qua ADFLOW_QPS_BACKOFF không hợp lệ, dùng {default:g}.")
        return default
    if value > 60:
        note_number("ADFLOW_QPS_BACKOFF", "Chỉnh ADFLOW_QPS_BACKOFF về 60.")
        return 60.0
    return value


def _status_lag(mode: str = "") -> float:
    selected = normalize_mode(mode, "mock") if (mode or "").strip() else effective_mode()
    return safety_wait("ADFLOW_STATUS_LAG", 60.0, selected)


_status_lock = threading.Lock()
_status_writes: dict[tuple[str, str], tuple[str, float]] = {}


def note_status_write(kind: str, object_ids: list, status: str) -> None:
    """Nhớ lệnh tắt/xoá/bật. campaign/get có thể chậm tới khoảng 60 giây."""
    when = time.monotonic()
    wall = time.time()
    wanted = str(status or "").upper()
    with _status_lock:
        for object_id in object_ids or []:
            if object_id:
                _status_writes[(kind, str(object_id))] = (wanted, when, wall)


def recent_status(kind: str, object_id: str) -> str:
    """Lệnh trạng thái vừa gửi, còn trong cửa sổ tin. Rỗng nếu không có."""
    with _status_lock:
        remembered = _status_writes.get((kind, str(object_id or "")))
    if not remembered:
        return ""
    status, when = remembered[0], remembered[1]
    if time.monotonic() - when > _status_lag():
        return ""
    return status


def operation_status_of(row: dict) -> str:
    """Tin lệnh vừa gửi khi get còn chậm.

    DISABLE không che trạng thái GET, kể cả ENABLE. Cửa sổ 60 giây không áp cho lệnh tắt.
    DELETE vẫn được tin trong cửa sổ, vì get có thể còn hiện DISABLE khoảng 60 giây.
    """
    current = str((row or {}).get("operation_status") or "").strip().upper()
    if row.get("ad_id"):
        kind, key = "ad", "ad_id"
    elif row.get("adgroup_id"):
        kind, key = "adgroup", "adgroup_id"
    else:
        kind, key = "campaign", "campaign_id"
    object_id = str((row or {}).get(key) or "")
    if not object_id:
        return current
    with _status_lock:
        remembered = _status_writes.get((kind, object_id))
    if not remembered:
        return current
    status, when = remembered[0], remembered[1]
    if time.monotonic() - when > _status_lag():
        return current
    if status in {"DELETE", "DELETED"} and current != "ENABLE":
        return "DELETE"
    if current and current != status:
        return current
    return status or current


class _AdvertiserThrottle:
    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._next: dict[str, float] = {}

    def wait(self, advertiser_id: str, mode: str = "") -> None:
        limit = _qps_limit(mode)
        if limit <= 0 or not advertiser_id:
            return
        gap = 1.0 / limit
        with self._guard:
            now = time.monotonic()
            nxt = self._next.get(advertiser_id, 0.0)
            delay = max(0.0, nxt - now)
            self._next[advertiser_id] = max(now, nxt) + gap
        if delay:
            time.sleep(delay)


_throttle = _AdvertiserThrottle()
_VN_TZ = timezone(timedelta(hours=7))


# QL-31: giới hạn chung cho cả app. TikTok đếm QPS/QPM theo developer app, không theo
# tài khoản. Đọc song song (đọc lại, báo cáo, sự kiện pixel) phải chia một xô token.
# Ghi và lệnh dừng đi làn ưu tiên: luôn giữ chỗ trống, không xếp sau hàng đọc.
APP_QPS_LIVE = 8.0
APP_QPM_LIVE = 500.0
_READ_RESERVE_QPS = 1
_READ_RESERVE_QPM = 20


def _positive_env(name: str, default: float, ceiling: float) -> float:
    raw = (env(name, "") or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        note_number(name, f"Bỏ qua {name} không hợp lệ, dùng {default:g}.")
        return default
    if not math.isfinite(value) or value < 0 or value > ceiling:
        note_number(name, f"Bỏ qua {name} không hợp lệ, dùng {default:g}.")
        return default
    return value


def app_limits(mode: str = "") -> tuple[float, float]:
    """(QPS, QPM) cho cả app. Live mặc định 8/500. Mock tắt trừ khi đặt biến môi trường."""
    selected = normalize_mode(mode, "mock") if (mode or "").strip() else effective_mode()
    if selected == "live":
        qps, qpm = APP_QPS_LIVE, APP_QPM_LIVE
    else:
        qps, qpm = 0.0, 0.0
    return _positive_env("ADFLOW_APP_QPS", qps, 50), _positive_env("ADFLOW_APP_QPM", qpm, 3000)


class _AppRateLimiter:
    """Cửa sổ trượt 1 giây và 60 giây. Đọc chừa lại chỗ cho ghi; ghi không chờ sau đọc."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._sec: list[float] = []
        self._min: list[float] = []
        self._priority_waiting = 0

    def reset(self) -> None:
        with self._cond:
            self._sec.clear()
            self._min.clear()
            self._cond.notify_all()

    def _trim(self, now: float) -> None:
        while self._sec and now - self._sec[0] >= 1.0:
            self._sec.pop(0)
        while self._min and now - self._min[0] >= 60.0:
            self._min.pop(0)

    def acquire(self, qps: float, qpm: float, *, priority: bool = False, sleep=None) -> float:
        """Chờ tới khi được gửi. Trả số giây đã chờ."""
        if qps <= 0 and qpm <= 0:
            return 0.0
        started = time.monotonic()
        cap_sec = qps if priority or qps < 2 else qps - _READ_RESERVE_QPS
        cap_min = qpm if priority or qpm < 2 * _READ_RESERVE_QPM else qpm - _READ_RESERVE_QPM
        with self._cond:
            if priority:
                self._priority_waiting += 1
            try:
                while True:
                    now = time.monotonic()
                    self._trim(now)
                    wait = 0.0
                    if qps > 0 and len(self._sec) >= cap_sec:
                        wait = max(wait, 1.0 - (now - self._sec[0]) if self._sec else 0.05)
                    if qpm > 0 and len(self._min) >= cap_min:
                        wait = max(wait, 60.0 - (now - self._min[0]) if self._min else 0.05)
                    yield_to_write = (not priority) and self._priority_waiting > 0
                    if wait <= 0 and not yield_to_write:
                        self._sec.append(now)
                        self._min.append(now)
                        return time.monotonic() - started
                    self._cond.wait(timeout=max(0.01, min(wait or 0.05, 1.0)))
            finally:
                if priority:
                    self._priority_waiting -= 1
                    self._cond.notify_all()


_app_limiter = _AppRateLimiter()


# Cột cần cho màn Quản lý chiến dịch. Đọc trước khi ghi (_drift) vẫn lấy đủ cột.
LIST_FIELDS = {
    "campaign": [
        "campaign_id", "campaign_name", "operation_status", "secondary_status", "budget",
        "budget_mode", "budget_optimize_on", "campaign_automation_type",
        "is_smart_performance_campaign", "objective_type", "modify_time",
    ],
    "adgroup": [
        "adgroup_id", "adgroup_name", "campaign_id", "campaign_name", "operation_status",
        "secondary_status", "budget", "budget_mode", "modify_time",
    ],
}
# Nếu TikTok từ chối tham số fields (40002), quay về đọc đủ cột cho tới khi tắt app.
_SLIM_REFUSED: set[str] = set()


def _token_optional(path: str) -> bool:
    """Đổi mã OAuth không gửi Access-Token. Mọi path khác cần token trước khi mở socket."""
    text = path if str(path).startswith("/") else "/" + str(path or "")
    base = text.split("?", 1)[0].rstrip("/")
    return base.endswith("/oauth2/access_token") or base.endswith("/oauth2/advertiser/get")


def _advertiser_of(params: dict | None, body: dict | None) -> str:
    if isinstance(body, dict) and body.get("advertiser_id"):
        return str(body.get("advertiser_id"))
    if isinstance(params, dict) and params.get("advertiser_id"):
        return str(params.get("advertiser_id"))
    return ""


def _is_write_path(path: str) -> bool:
    markers = ("/create/", "/update/", "/status/update/", "/budget/update/")
    return any(marker in str(path or "") for marker in markers)


def _allowlisted_disable(path: str, body: dict | None) -> bool:
    """Dừng khẩn cấp và halt-DISABLE vẫn thử một lần dù path đang bị pause 40100."""
    status = str((body or {}).get("operation_status") or "").upper()
    if status != "DISABLE" or "status/update" not in str(path or ""):
        return False
    from money_gateway import _ACTIVE

    return _ACTIVE.get() in ("halt_disable", "emergency_stop")


APP_THROTTLE_CODES = {"40100", "40016"}
APP_THROTTLE_SECONDS = 300.0
_ENDPOINT_PAUSE: dict[tuple[str, str, str], tuple[str, float]] = {}


def clear_endpoint_pauses() -> None:
    """Xoá cờ giới hạn trong process. Test gọi trước và sau mỗi ca."""
    _ENDPOINT_PAUSE.clear()


def _app_throttle_code(payload: dict | None) -> str:
    if not isinstance(payload, dict):
        return ""
    code = str(payload.get("code") if payload.get("code") is not None else "")
    return code if code in APP_THROTTLE_CODES else ""


def _is_qps(payload: dict, http_code: int | None = None) -> bool:
    """40100 và 40016 không retry dồn. Đó là giới hạn app, dừng endpoint 300 giây."""
    if _app_throttle_code(payload):
        return False
    if http_code == 429:
        return True
    return "qps" in str(payload.get("message") or "").lower()


def request_timeout() -> float:
    """Timeout HTTP. 0, số âm và nan bị bỏ, dùng 30 giây. Dưới 1 giây được nâng lên 1."""
    raw = (env("ADFLOW_REQUEST_TIMEOUT", "") or "").strip()
    if not raw:
        return 30.0
    try:
        value = float(raw)
    except (TypeError, ValueError):
        note_number("ADFLOW_REQUEST_TIMEOUT", "Bỏ qua ADFLOW_REQUEST_TIMEOUT không hợp lệ, dùng 30.")
        return 30.0
    if not math.isfinite(value) or value <= 0 or value > 180:
        note_number("ADFLOW_REQUEST_TIMEOUT", "Bỏ qua ADFLOW_REQUEST_TIMEOUT không hợp lệ, dùng 30.")
        return 30.0
    if value < 1:
        note_number("ADFLOW_REQUEST_TIMEOUT", "Chỉnh ADFLOW_REQUEST_TIMEOUT về 1.")
        return 1.0
    return value


def late_margin() -> float:
    """Số giây cộng thêm sau timeout để request vẫn có thể tới TikTok. Âm, nan hoặc quá lớn thì dùng 5."""
    raw = (env("ADFLOW_LATE_MARGIN", "") or "").strip()
    if not raw:
        return 5.0
    try:
        value = float(raw)
    except (TypeError, ValueError):
        note_number("ADFLOW_LATE_MARGIN", "Bỏ qua ADFLOW_LATE_MARGIN không hợp lệ, dùng 5.")
        return 5.0
    if not math.isfinite(value) or value < 0 or value > 600:
        note_number("ADFLOW_LATE_MARGIN", "Bỏ qua ADFLOW_LATE_MARGIN không hợp lệ, dùng 5.")
        return 5.0
    return value


# File đọc không có trong danh sách endpoint Sandbox. sandbox-ads trả 40010.
SANDBOX_HOST = "sandbox-ads.tiktok.com"
SANDBOX_BLOCKED_READS = (
    "/file/video/ad/info/",
    "/file/video/ad/search/",
    "/file/video/suggestcover/",
)
FILE_HOST_PATHS = SANDBOX_BLOCKED_READS + (
    "/file/image/ad/upload/",
    "/file/temporarily/upload/",
)
# HTTP 404 không phải JSON: endpoint không có trên host này. Nhớ theo mode trong phiên, không gọi lại.
_UNAVAILABLE_ENDPOINTS: set[tuple[str, str, str]] = set()


def clear_unavailable_endpoints() -> None:
    _UNAVAILABLE_ENDPOINTS.clear()


class TikTokAPI:
    def __init__(self, api_base: str, access_token: str = "", timeout: float | None = None, file_base: str | None = None, mode: str = ""):
        self.api_base = api_base.rstrip("/")
        self.file_base = (file_base or api_base).rstrip("/")
        self.access_token = access_token
        self.mode = (mode or "").strip().lower()
        self.timeout = request_timeout() if timeout is None else timeout
        self.last_request_id = ""

    def _host(self, url: str) -> str:
        return (urllib.parse.urlsplit(url).hostname or "").lower().rstrip(".")

    def _refuse_off_sandbox(self, url: str) -> None:
        """Token Sandbox không ra host khác. mode=sandbox vẫn chặn khi client được tạo thẳng."""
        origin = self._host(self.api_base)
        dest = self._host(url)
        if self.mode != "sandbox" and origin != SANDBOX_HOST:
            return
        if dest == SANDBOX_HOST:
            return
        if dest == origin and dest != "business-api.tiktok.com":
            return
        raise TikTokError("Sandbox không gửi token ra ngoài sandbox-ads.tiktok.com.")

    def _base_for(self, path: str) -> str:
        path = path if path.startswith("/") else "/" + path
        if path in FILE_HOST_PATHS:
            return self.file_base
        return self.api_base

    def _endpoint_key(self, path: str) -> tuple[str, str, str]:
        path = path if path.startswith("/") else "/" + path
        return (self.mode or "mock", self._host(self._base_for(path)), path)

    def _remember_unavailable(self, path: str) -> None:
        _UNAVAILABLE_ENDPOINTS.add(self._endpoint_key(path))

    def _unavailable(self, path: str) -> bool:
        return self._endpoint_key(path) in _UNAVAILABLE_ENDPOINTS

    def _skip_sandbox_read(self, path: str) -> None:
        if self.mode == "sandbox" and path in SANDBOX_BLOCKED_READS:
            raise TikTokError("Sandbox không hỗ trợ endpoint đọc file này.", code=40010)

    def _offline_message(self, exc: BaseException) -> str:
        reason = getattr(exc, "reason", None)
        text = str(reason if reason not in (None, "") else exc)
        token = self.access_token or ""
        if token and token in text:
            text = text.replace(token, "")
        text = " ".join(text.split())
        if not text:
            return "Không kết nối được TikTok API."
        return f"Không kết nối được TikTok API: {text}"[:300]

    def _url(self, path: str, params: dict | None = None) -> str:
        path = path if path.startswith("/") else "/" + path
        url = self._base_for(path) + path
        if params:
            clean = {key: value for key, value in params.items() if value is not None and value != ""}
            for key, value in list(clean.items()):
                if isinstance(value, (list, dict)):
                    clean[key] = json.dumps(value, ensure_ascii=False)
            url += "?" + urllib.parse.urlencode(clean)
        return url

    def _remember_pause(self, path: str, code: str) -> None:
        _ENDPOINT_PAUSE[self._endpoint_key(path)] = (str(code), time.monotonic() + APP_THROTTLE_SECONDS)

    def _paused(self, path: str) -> str:
        key = self._endpoint_key(path)
        item = _ENDPOINT_PAUSE.get(key)
        if not item:
            return ""
        code, until = item
        if time.monotonic() >= until:
            _ENDPOINT_PAUSE.pop(key, None)
            return ""
        return code

    def _request(self, method: str, path: str, *, params: dict | None = None, body: dict | None = None, files: dict | None = None) -> dict:
        from money_gateway import assert_gateway

        assert_gateway(path, body)
        if not (self.access_token or "").strip() and not _token_optional(path):
            raise TikTokError("Chưa kết nối TikTok. Không gửi request.")
        if self._unavailable(path):
            raise TikTokError("HTTP 404", code=404, ambiguous=False)
        paused = self._paused(path)
        if paused and not _allowlisted_disable(path, body):
            raise TikTokError("TikTok đang giới hạn tốc độ của app, thử lại sau 5 phút", code=int(paused))
        advertiser_id = _advertiser_of(params, body)
        last_qps: TikTokError | None = None
        priority = method != "GET" or _is_write_path(path) or _allowlisted_disable(path, body)
        for attempt in range(1, 5):
            qps, qpm = app_limits(self.mode)
            waited = _app_limiter.acquire(qps, qpm, priority=priority)
            _throttle.wait(advertiser_id, self.mode)
            try:
                payload = self._timed_once(method, path, waited, params=params, body=body, files=files)
            except TikTokError as exc:
                if str(exc.code) == "404":
                    raise
                if str(exc.code) in APP_THROTTLE_CODES:
                    self._remember_pause(path, str(exc.code))
                    raise
                if _is_qps({"code": exc.code, "message": str(exc)}) and attempt < 4:
                    last_qps = exc
                    time.sleep(_qps_backoff(attempt))
                    continue
                raise
            if isinstance(payload, dict) and str(payload.get("code") or "") in APP_THROTTLE_CODES:
                self._remember_pause(path, str(payload.get("code")))
                raise TikTokError(
                    "TikTok đang giới hạn tốc độ của app, thử lại sau 5 phút",
                    code=payload.get("code"),
                    request_id=payload.get("request_id") or "",
                )
            if isinstance(payload, dict) and _is_qps(payload) and attempt < 4:
                last_qps = TikTokError(payload.get("message") or "QPS", code=payload.get("code"), request_id=payload.get("request_id") or "")
                time.sleep(_qps_backoff(attempt))
                continue
            if isinstance(payload, dict):
                self.last_request_id = str(payload.get("request_id") or "")
            if isinstance(payload, dict) and payload.get("code") not in (0, "0", None, None):
                message = payload.get("message") or "TikTok API lỗi"
                code = payload.get("code")
                request_id = payload.get("request_id") or ""
                if str(code) == "20001":
                    raise TikTokPartial(message, payload.get("data") or {}, request_id=request_id)
                progressing = in_progress_create(str(message), code)
                ambiguous = progressing or (str(code) in {"50000", "50002"} and _is_write_path(path))
                raise TikTokError(
                    message,
                    code=code,
                    request_id=request_id,
                    ambiguous=ambiguous,
                    in_progress=progressing,
                )
            if isinstance(payload, dict) and "data" in payload and payload.get("code") in (0, "0", None):
                return payload.get("data")
            return payload
        raise last_qps or TikTokError("TikTok giới hạn QPS.", code=40100)

    def _once(self, method: str, path: str, *, params: dict | None = None, body: dict | None = None, files: dict | None = None) -> dict:
        if not (self.access_token or "").strip() and not _token_optional(path):
            raise TikTokError("Chưa kết nối TikTok. Không gửi request.")
        url = self._url(path, params if method == "GET" else None)
        self._refuse_off_sandbox(url)
        if release_build():
            host = (urllib.parse.urlparse(url).hostname or "").lower()
            if host == SANDBOX_HOST:
                raise TikTokError("Bản bán không gọi máy chủ Sandbox của TikTok.")
        headers = {"Accept": "application/json"}
        data = None
        if self.access_token:
            headers["Access-Token"] = self.access_token
        if files:
            boundary = "----adflow" + uuid.uuid4().hex
            headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
            data = _encode_multipart(boundary, body or {}, files)
        elif body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            ambiguous = exc.code >= 500 or exc.code in (408, 429)
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                if exc.code == 404:
                    self._remember_unavailable(path)
                    raise TikTokError("HTTP 404", code=404, ambiguous=False) from exc
                raise TikTokError(f"HTTP {exc.code}", code=exc.code, ambiguous=ambiguous or exc.code >= 500) from exc
            if _is_qps(payload, exc.code):
                return payload
            if ambiguous:
                raise TikTokError(payload.get("message") or f"HTTP {exc.code}", code=exc.code, request_id=payload.get("request_id") or "", ambiguous=True) from exc
            message = payload.get("message") or f"HTTP {exc.code}"
            code = payload.get("code") or exc.code
            progressing = in_progress_create(str(message), code)
            raise TikTokError(message, code=code, request_id=payload.get("request_id") or "", ambiguous=progressing, in_progress=progressing) from exc
        except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as exc:
            raise TikTokError(self._offline_message(exc), ambiguous=True) from exc
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise TikTokError("Phản hồi TikTok không phải JSON") from exc
        return payload if isinstance(payload, dict) else {"data": payload}

    def _timed_once(self, method: str, path: str, waited, **kw) -> dict:
        sent = time.monotonic()
        try:
            return self._once(method, path, **kw)
        finally:
            took = time.monotonic() - sent
            if took > 3.0 or (waited or 0) > 3.0:
                # Để «Gửi báo lỗi» cho thấy TikTok chậm hay app tự xếp hàng (giới hạn tốc độ).
                logging.getLogger("adflow.tiktok").warning(
                    "TikTok chậm: %s %s mất %.1fs (chờ giới hạn tốc độ %.1fs)", method, path, took, float(waited or 0)
                )

    def exchange_token(self, app_id: str, secret: str, auth_code: str) -> dict:
        # oauth2/access_token không cần Access-Token
        saved = self.access_token
        self.access_token = ""
        try:
            return self._request(
                "POST",
                "/oauth2/access_token/",
                body={"app_id": app_id, "secret": secret, "auth_code": auth_code},
            )
        finally:
            self.access_token = saved

    def bc_get(self, page: int = 1, page_size: int = 50) -> dict:
        size = page_size if isinstance(page_size, int) else 50
        size = min(50, max(1, size))
        return self._request("GET", "/bc/get/", params={"page": max(1, int(page or 1)), "page_size": size})

    def bc_asset_get(self, bc_id: str, asset_type: str, page: int = 1) -> dict:
        return self._request(
            "GET",
            "/bc/asset/get/",
            params={"bc_id": bc_id, "asset_type": asset_type, "page": page, "page_size": 50},
        )

    def advertiser_info(self, advertiser_ids: list[str]) -> dict:
        return self._request("GET", "/advertiser/info/", params={"advertiser_ids": advertiser_ids})

    def pixel_list(self, advertiser_id: str, pixel_id: str = "") -> dict:
        """Mọi trang pixel (TikTok cho tối đa 20/trang). Bản RC chỉ đọc trang 1 nên TK >20 pixel mất pixel."""
        rows: list[dict] = []
        page = 1
        info: dict = {}
        while page <= 50:
            params = {"advertiser_id": advertiser_id, "page": page, "page_size": 20}
            if pixel_id:
                params["filtering"] = {"pixel_id": str(pixel_id)}
            data = self._request("GET", "/pixel/list/", params=params) or {}
            rows.extend(data.get("pixels") or data.get("list") or [])
            info = data.get("page_info") if isinstance(data.get("page_info"), dict) else {}
            try:
                total = int(info.get("total_page") or 1)
            except (TypeError, ValueError):
                total = 1
            if page >= total:
                break
            page += 1
        return {"pixels": rows, "page_info": info}

    def pixel_event_stats(self, advertiser_id: str, pixel_ids: list[str], start_date: str, end_date: str) -> dict:
        """QL-28: số lần bắn theo sự kiện (tối đa 10 pixel, 30 ngày, giờ UTC). Chỉ đọc."""
        return self._request(
            "GET",
            "/pixel/event/stats/",
            params={"advertiser_id": advertiser_id, "pixel_ids": [str(item) for item in pixel_ids][:10],
                    "date_range": {"start_date": start_date, "end_date": end_date}},
        )

    MUSIC_SEARCH_TYPES = ("SEARCH_BY_KEYWORD", "SEARCH_BY_RECOMMEND", "SEARCH_BY_LIKED", "SEARCH_BY_HISTORY", "SEARCH_BY_MUSIC_ID", "SEARCH_BY_SOURCE")

    def music_list(self, advertiser_id: str, search_type: str = "SEARCH_BY_LIKED", *, keyword: str = "",
                   image_urls: list | None = None, sources: list | None = None, page: int = 1, page_size: int = 200) -> dict:
        """QL-28 B: nhạc cho carousel (/file/music/get/, music_scene=CAROUSEL_ADS). Chỉ đọc.

        TikTok bắt buộc search_type khi music_scene=CAROUSEL_ADS. KEYWORD cần keyword; RECOMMEND cần image_urls;
        SOURCE cần sources (với carousel chỉ USER). page/page_size chỉ có tác dụng với KEYWORD/HISTORY/SOURCE.
        """
        if search_type not in self.MUSIC_SEARCH_TYPES:
            raise ValueError(f"search_type không hợp lệ: {search_type}")
        params: dict = {"advertiser_id": advertiser_id, "music_scene": "CAROUSEL_ADS", "search_type": search_type}
        filtering: dict = {}
        if search_type == "SEARCH_BY_KEYWORD":
            filtering["keyword"] = keyword
        if search_type == "SEARCH_BY_RECOMMEND":
            filtering["image_urls"] = [str(u) for u in (image_urls or []) if str(u).strip()]
        if search_type == "SEARCH_BY_SOURCE":
            filtering["sources"] = list(sources or ["USER"])
        if filtering:
            params["filtering"] = filtering
        if search_type in ("SEARCH_BY_KEYWORD", "SEARCH_BY_HISTORY", "SEARCH_BY_SOURCE"):
            params["page"] = int(page)
            params["page_size"] = max(1, min(int(page_size), 200))
        return self._request("GET", "/file/music/get/", params=params)

    def image_info(self, advertiser_id: str, image_ids: list) -> dict:
        """Đọc image_url của ảnh đã tải lên tài khoản (/file/image/ad/info/, tối đa 100 ID). Chỉ đọc."""
        return self._request("GET", "/file/image/ad/info/",
                             params={"advertiser_id": advertiser_id, "image_ids": [str(x) for x in image_ids][:100]})

    def custom_conversion_list(self, advertiser_id: str, pixel_id: str) -> dict:
        """QL-28: chuyển đổi tùy chỉnh gắn với một pixel. Chỉ đọc."""
        return self._request(
            "GET",
            "/custom_conversion/list/",
            params={"advertiser_id": advertiser_id, "event_source_type": "PIXEL", "event_source_id": str(pixel_id),
                    "page": 1, "page_size": 1000},
        )

    def identity_get(self, advertiser_id: str, identity_type: str = "", authorized_bc_id: str = "") -> dict:
        params = {"advertiser_id": advertiser_id, "page": 1, "page_size": 20}
        if identity_type:
            params["identity_type"] = identity_type
        if authorized_bc_id:
            # BC_AUTH_TT: TikTok chỉ trả tài khoản TikTok của BC đã liên kết với TKQC khi có identity_authorized_bc_id.
            params["identity_authorized_bc_id"] = authorized_bc_id
        return self._request("GET", "/identity/get/", params=params)

    def identity_create(self, body: dict) -> dict:
        return self._request("POST", "/identity/create/", body=body)

    def video_info(self, advertiser_id: str, video_id: str) -> dict:
        self._skip_sandbox_read("/file/video/ad/info/")
        return self._request(
            "GET",
            "/file/video/ad/info/",
            params={"advertiser_id": advertiser_id, "video_ids": [video_id]},
        )

    def video_search(self, advertiser_id: str, video_id: str) -> dict:
        self._skip_sandbox_read("/file/video/ad/search/")
        return self._request(
            "GET",
            "/file/video/ad/search/",
            params={
                "advertiser_id": advertiser_id,
                "filtering": {"video_ids": [video_id]},
                "page": 1,
                "page_size": 1,
            },
        )

    def video_suggestcover(self, advertiser_id: str, video_id: str, poster_number: int = 1) -> dict:
        self._skip_sandbox_read("/file/video/suggestcover/")
        return self._request(
            "GET",
            "/file/video/suggestcover/",
            params={"advertiser_id": advertiser_id, "video_id": video_id, "poster_number": poster_number},
        )

    def upload_video_by_id(self, advertiser_id: str, video_id: str) -> dict:
        return self._request(
            "POST",
            "/file/video/ad/upload/",
            body={"advertiser_id": advertiser_id, "upload_type": "UPLOAD_BY_VIDEO_ID", "video_id": video_id},
        )

    def upload_video(self, advertiser_id: str, path: str) -> dict:
        file_path = Path(path)
        digest = hashlib.md5(file_path.read_bytes()).hexdigest()
        return self._request(
            "POST",
            "/file/video/ad/upload/",
            body={"advertiser_id": advertiser_id, "upload_type": "UPLOAD_BY_FILE", "video_signature": digest},
            files={"video_file": file_path},
        )

    def upload_image_by_url(self, advertiser_id: str, image_url: str) -> dict:
        if not poster_url_allowed(image_url, mode=self.mode):
            raise TikTokError("URL ảnh bìa không được phép.")
        return self._request(
            "POST",
            "/file/image/ad/upload/",
            body={"advertiser_id": advertiser_id, "upload_type": "UPLOAD_BY_URL", "image_url": image_url},
        )

    def upload_temporary(self, advertiser_id: str, path: str, content_type: str = "image", name: str | None = None) -> dict:
        """POST /file/temporarily/upload/ — upload_type FILE, content_type image|video|music|playable."""
        file_path = Path(path)
        digest = hashlib.md5(file_path.read_bytes()).hexdigest()
        return self._request(
            "POST",
            "/file/temporarily/upload/",
            body={
                "advertiser_id": advertiser_id,
                "upload_type": "FILE",
                "content_type": content_type,
                "signature": digest,
                "name": (name or file_path.name)[:100],
            },
            files={"file": file_path},
        )

    def upload_image_file(self, advertiser_id: str, path: str, file_name: str | None = None) -> dict:
        file_path = Path(path)
        digest = hashlib.md5(file_path.read_bytes()).hexdigest()
        return self._request(
            "POST",
            "/file/image/ad/upload/",
            body={"advertiser_id": advertiser_id, "upload_type": "UPLOAD_BY_FILE", "image_signature": digest, "file_name": (file_name or file_path.name)[:100]},
            files={"image_file": file_path},
        )

    def upload_music(self, advertiser_id: str, path: str, file_name: str | None = None, scene: str = "CAROUSEL_ADS") -> dict:
        """POST /file/music/upload/ (multipart). Carousel: chỉ MP3, tối đa 10MB. Trả data có music_id.

        music_id nhạc tự tải lên chỉ thuộc tài khoản đã tải, nên chạy hàng loạt phải tải cho từng TK.
        """
        file_path = Path(path)
        digest = hashlib.md5(file_path.read_bytes()).hexdigest()
        return self._request(
            "POST",
            "/file/music/upload/",
            body={
                "advertiser_id": advertiser_id,
                "music_scene": scene,
                "upload_type": "UPLOAD_BY_FILE",
                "music_signature": digest,
                "file_name": (file_name or file_path.name)[:100],
            },
            files={"music_file": file_path},
        )

    def upload_image_by_file_id(self, advertiser_id: str, file_id: str, file_name: str) -> dict:
        return self._request(
            "POST",
            "/file/image/ad/upload/",
            body={
                "advertiser_id": advertiser_id,
                "upload_type": "UPLOAD_BY_FILE_ID",
                "file_id": file_id,
                "file_name": file_name[:100],
            },
        )

    def upload_image(self, advertiser_id: str, path: str) -> dict:
        file_path = Path(path)
        try:
            return self.upload_image_file(advertiser_id, str(file_path))
        except TikTokError as exc:
            if not _image_upload_deprecated(exc):
                raise
            # 51004 không có path BindImagesToOwner. Tài liệu gắn file bằng file_id, cùng host.
            staged = self.upload_temporary(advertiser_id, str(file_path), "image")
            file_id = file_upload_id(staged, "file_id")
            return self.upload_image_by_file_id(advertiser_id, file_id, file_path.name)

    def tool_region(self, advertiser_id: str, placements: list[str], objective_type: str) -> dict:
        return self._request(
            "GET",
            "/tool/region/",
            params={"advertiser_id": advertiser_id, "placements": placements, "objective_type": objective_type},
        )

    def tool_interest_category(self, advertiser_id: str) -> dict:
        return self._request(
            "GET",
            "/tool/interest_category/",
            params={"advertiser_id": advertiser_id, "version": 2},
        )

    def campaign_create(self, body: dict) -> dict:
        return self._request("POST", "/campaign/create/", body=body)

    def adgroup_create(self, body: dict) -> dict:
        return self._request("POST", "/adgroup/create/", body=body)

    def ad_create(self, body: dict) -> dict:
        return self._request("POST", "/ad/create/", body=body)

    def gmv_max_campaign_create(self, body: dict) -> dict:
        return self._request("POST", "/campaign/gmv_max/create/", body=body)

    def rf_inventory_estimate(self, body: dict) -> dict:
        return self._request("POST", "/rf/inventory/estimate/", body=body)

    def adgroup_rf_create(self, body: dict) -> dict:
        return self._request("POST", "/adgroup/rf/create/", body=body)

    def smart_plus_campaign_create(self, body: dict) -> dict:
        return self._request("POST", "/smart_plus/campaign/create/", body=body)

    def smart_plus_adgroup_create(self, body: dict) -> dict:
        return self._request("POST", "/smart_plus/adgroup/create/", body=body)

    def smart_plus_ad_create(self, body: dict) -> dict:
        return self._request("POST", "/smart_plus/ad/create/", body=body)

    def _paged(self, path: str, advertiser_id: str, fields: list[str] | None = None) -> dict:
        rows: list[dict] = []
        page = 1
        while page <= 100:
            params = {"advertiser_id": advertiser_id, "page": page, "page_size": 1000}
            if fields:
                params["fields"] = list(fields)
            data = self._request("GET", path, params=params)
            info = data.get("page_info") if isinstance(data, dict) else None
            if not isinstance(info, dict) or "total_page" not in info:
                raise TikTokError("TikTok không trả page_info hợp lệ. Không dùng danh sách thiếu.")
            try:
                total = int(info.get("total_page"))
            except (TypeError, ValueError):
                raise TikTokError("TikTok không trả page_info hợp lệ. Không dùng danh sách thiếu.")
            rows.extend(data.get("list") or [])
            if total <= page:
                return {"list": rows, "page_info": info}
            page += 1
        raise TikTokError("Danh sách TikTok dài hơn 100 trang. Không dùng danh sách thiếu.")

    def campaign_get(self, advertiser_id: str) -> dict:
        return self._paged("/campaign/get/", advertiser_id)

    def list_slim(self, level: str, advertiser_id: str) -> dict:
        """Danh sách gọn cho màn Quản lý. Chỉ đọc. TikTok không nhận fields thì đọc đủ cột."""
        path = "/adgroup/get/" if level == "adgroup" else "/campaign/get/"
        if path not in _SLIM_REFUSED:
            try:
                return self._paged(path, advertiser_id, LIST_FIELDS["adgroup" if level == "adgroup" else "campaign"])
            except TikTokError as exc:
                if str(exc.code) != "40002":
                    raise
                _SLIM_REFUSED.add(path)
        return self._paged(path, advertiser_id)

    def smart_plus_campaign_get(self, advertiser_id: str) -> dict:
        return self._paged("/smart_plus/campaign/get/", advertiser_id)

    def smart_plus_adgroup_get(self, advertiser_id: str) -> dict:
        return self._paged("/smart_plus/adgroup/get/", advertiser_id)

    def smart_plus_ad_get(self, advertiser_id: str) -> dict:
        return self._paged("/smart_plus/ad/get/", advertiser_id)

    def adgroup_get(self, advertiser_id: str) -> dict:
        return self._paged("/adgroup/get/", advertiser_id)

    def ad_get(self, advertiser_id: str) -> dict:
        return self._paged("/ad/get/", advertiser_id)

    def campaign_status_update(self, advertiser_id: str, campaign_ids: list[str], status: str) -> dict:
        data = self._request(
            "POST",
            "/campaign/status/update/",
            body={"advertiser_id": advertiser_id, "campaign_ids": campaign_ids, "operation_status": status},
        )
        note_status_write("campaign", campaign_ids, status)
        return data

    def adgroup_status_update(self, advertiser_id: str, adgroup_ids: list[str], status: str) -> dict:
        data = self._request(
            "POST",
            "/adgroup/status/update/",
            body={"advertiser_id": advertiser_id, "adgroup_ids": adgroup_ids, "operation_status": status},
        )
        note_status_write("adgroup", adgroup_ids, status)
        return data

    def ad_status_update(self, advertiser_id: str, ad_ids: list[str], status: str) -> dict:
        data = self._request(
            "POST",
            "/ad/status/update/",
            body={"advertiser_id": advertiser_id, "ad_ids": ad_ids, "operation_status": status},
        )
        note_status_write("ad", ad_ids, status)
        return data

    def smart_plus_campaign_status_update(self, advertiser_id: str, campaign_ids: list[str], status: str) -> dict:
        data = self._request(
            "POST",
            "/smart_plus/campaign/status/update/",
            body={"advertiser_id": advertiser_id, "campaign_ids": campaign_ids, "operation_status": status},
        )
        note_status_write("campaign", campaign_ids, status)
        return data

    def smart_plus_adgroup_status_update(self, advertiser_id: str, adgroup_ids: list[str], status: str) -> dict:
        data = self._request(
            "POST",
            "/smart_plus/adgroup/status/update/",
            body={"advertiser_id": advertiser_id, "adgroup_ids": adgroup_ids, "operation_status": status},
        )
        note_status_write("adgroup", adgroup_ids, status)
        return data

    def smart_plus_ad_status_update(self, advertiser_id: str, ad_ids: list[str], status: str) -> dict:
        data = self._request(
            "POST",
            "/smart_plus/ad/status/update/",
            body={"advertiser_id": advertiser_id, "smart_plus_ad_ids": ad_ids, "operation_status": status},
        )
        note_status_write("ad", ad_ids, status)
        return data

    def _budget_mode_of(self, advertiser_id: str, adgroup_id: str) -> str:
        """Đọc budget_mode trên adgroup/get. Lỗi hoặc không thấy nhóm thì không đoán lifetime."""
        data = self.adgroup_get(advertiser_id)
        for row in data.get("list") or []:
            if str(row.get("adgroup_id") or "") == str(adgroup_id):
                mode = str(row.get("budget_mode") or "")
                if not mode:
                    raise TikTokError("Không đọc được budget_mode của nhóm quảng cáo.")
                return mode
        raise TikTokError("Không thấy nhóm quảng cáo để đọc budget_mode.")

    def adgroup_budget_update(self, advertiser_id: str, adgroup_id: str, budget: float) -> dict:
        """Chọn mảng theo budget_mode. Lifetime → budget. Ngày / ngày động → scheduled_budget."""
        mode = self._budget_mode_of(advertiser_id, adgroup_id)
        if mode == "BUDGET_MODE_INFINITE":
            raise TikTokError("Không sửa ngân sách không giới hạn.", code=40002)
        return self.adgroup_budgets_update(advertiser_id, mode, [{"adgroup_id": adgroup_id, "budget": budget}])

    def adgroup_scheduled_budget_update(self, advertiser_id: str, adgroup_id: str, budget: float) -> dict:
        """Daily / dynamic daily: mảng scheduled_budget, hiệu lực khoảng 00:00 giờ tài khoản."""
        return self.adgroup_budgets_update(advertiser_id, "BUDGET_MODE_DAY", [{"adgroup_id": adgroup_id, "budget": budget}])

    def adgroup_budgets_update(self, advertiser_id: str, budget_mode: str, rows: list[dict]) -> dict:
        """Tối đa 20 id. `rows` là {adgroup_id, budget}. Docs: https://business-api.tiktok.com/portal/docs/update-the-budgets-of-ad-groups/v1.3"""
        body = {"advertiser_id": advertiser_id, **adgroup_budget_body(budget_mode, rows)}
        return self._request("POST", "/adgroup/budget/update/", body=body)

    def campaign_update(self, advertiser_id: str, campaign_id: str, budget: float) -> dict:
        """Một campaign_id. budget_mode không gửi lên. Docs: https://business-api.tiktok.com/portal/docs/update-a-campaign/v1.3"""
        return self._request(
            "POST",
            "/campaign/update/",
            body={"advertiser_id": advertiser_id, "campaign_id": str(campaign_id), "budget": budget},
        )

    def report_integrated(self, advertiser_id: str, start_date: str = "", end_date: str = "") -> dict:
        """Báo cáo cấp tài khoản cho monitor. QL-29: TikTok bắt buộc start_date/end_date
        (trừ khi query_lifetime). Bản RC không gửi ngày nên trên Live có thể bị từ chối."""
        if not start_date or not end_date:
            today = datetime.now(timezone.utc).astimezone(_VN_TZ).strftime("%Y-%m-%d")
            start_date = start_date or today
            end_date = end_date or today
        return self._request(
            "GET",
            "/report/integrated/get/",
            params={
                "advertiser_id": advertiser_id,
                "report_type": "BASIC",
                "service_type": "AUCTION",
                "data_level": "AUCTION_ADVERTISER",
                "dimensions": ["advertiser_id"],
                "metrics": ["spend", "cpc", "cpm", "conversion", "complete_payment_roas"],
                "start_date": start_date,
                "end_date": end_date,
            },
        )

    def report_page(self, *, advertiser_ids: list[str], data_level: str, dimensions: list[str], metrics: list[str],
                    start_date: str, end_date: str, page: int = 1, page_size: int = 1000, filtering: list | None = None) -> dict:
        """QL-29: một trang /report/integrated/get/ (v1.3, BASIC, AUCTION). Chỉ đọc.

        advertiser_ids tối đa 5 mỗi lần ở v1.3. Một tài khoản thì gửi advertiser_id như bản cũ.
        """
        ids = [str(item) for item in advertiser_ids if str(item)]
        if not ids or len(ids) > 5:
            raise TikTokError("Báo cáo v1.3 nhận 1–5 tài khoản mỗi lần.")
        params = {
            "report_type": "BASIC",
            "service_type": "AUCTION",
            "data_level": data_level,
            "dimensions": list(dimensions),
            "metrics": list(metrics),
            "start_date": start_date,
            "end_date": end_date,
            "page": int(page),
            "page_size": int(page_size),
        }
        if len(ids) == 1:
            params["advertiser_id"] = ids[0]
        else:
            params["advertiser_ids"] = ids
        if filtering:
            params["filtering"] = filtering
        return self._request("GET", "/report/integrated/get/", params=params)

    def bc_member_invite(self, body: dict) -> dict:
        return self._request("POST", "/bc/member/invite/", body=body)

    def bc_member_get(self, bc_id: str, page: int = 1, page_size: int = 20) -> dict:
        """GET /bc/member/get/. Chỉ cần bc_id. page_size tối đa 20; 50 bị từ chối (40002).

        Không gửi lọc user_role. Token phải của user ADMIN trên Business Center đó.
        Thiếu quyền thường trả mã 40001.
        """
        size = page_size if isinstance(page_size, int) else 20
        size = min(20, max(1, size))
        return self._request(
            "GET",
            "/bc/member/get/",
            params={"bc_id": bc_id, "page": max(1, int(page or 1)), "page_size": size},
        )

    def bc_asset_assign(self, body: dict) -> dict:
        return self._request("POST", "/bc/asset/assign/", body=body)

    def bc_tt_account_assign(self, bc_id: str, asset_id: str, advertiser_id: str) -> dict:
        """Liên kết tài khoản TikTok của BC với một TKQC trong cùng BC (cần quyền Admin BC)."""
        return self._request(
            "POST",
            "/bc/asset/advertiser/assign/",
            body={"bc_id": str(bc_id), "asset_type": "TT_ACCOUNT", "asset_id": str(asset_id), "advertiser_id": str(advertiser_id)},
        )

    def bc_pixel_link_update(self, body: dict) -> dict:
        return self._request("POST", "/bc/pixel/link/update/", body=body)

    def auth_url(self, auth_base: str, app_id: str, redirect_uri: str, state: str) -> str:
        query = urllib.parse.urlencode({"app_id": app_id, "redirect_uri": redirect_uri, "state": state})
        base = auth_base.rstrip("/")
        # SANDBOX_AUTH và LIVE_AUTH đã gồm /portal/auth. Không nối thêm lần nữa.
        if not base.endswith("/portal/auth"):
            base += "/portal/auth"
        return base + "?" + query


def is_duplicate_material_name(exc: Exception) -> bool:
    """TikTok từ chối tên file đã có trong thư viện của TKQC («Duplicate material name»)."""
    text = str(exc).lower()
    return "duplicate material name" in text or ("material name" in text and "duplicat" in text)


# TikTok nhận video quảng cáo tới 500MB (giống giới hạn tải lên của app). Trước đây chặn ở 50MB
# nên video quay điện thoại dài một chút bị báo «File creative vượt 50MB» dù hợp lệ.
MAX_CREATIVE_BYTES = 500 * 1024 * 1024


def _encode_multipart(boundary: str, fields: dict, files: dict) -> bytes:
    chunks: list[bytes] = []
    for key, value in fields.items():
        chunks.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{value}\r\n".encode()
        )
    for key, path in files.items():
        file_path = Path(path)
        mime = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        if file_path.stat().st_size > MAX_CREATIVE_BYTES:
            raise TikTokError(f"File {file_path.name} vượt 500MB (giới hạn của TikTok). Hãy nén video rồi tải lại.")
        content = file_path.read_bytes()
        header = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"; filename=\"{file_path.name}\"\r\n"
            f"Content-Type: {mime}\r\n\r\n"
        ).encode()
        chunks.append(header + content + b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks)
