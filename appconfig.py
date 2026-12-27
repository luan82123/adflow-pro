"""Cấu hình cài đặt. Không nhúng App Secret vào mã nguồn hay file exe.

DATA_DIR là nơi ghi (SQLite, giấy phép, token, upload). RESOURCE_ROOT là tài nguyên
đọc (template, static, khoá công khai). Bản đóng gói onefile tách hai đường này:
tài nguyên nằm trong sys._MEIPASS, dữ liệu nằm ngoài thư mục giải nén.
"""

from __future__ import annotations

import logging
import math
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
RESOURCE_ROOT = ROOT
DATA_DIR = Path(os.environ.get("ADFLOW_DATA", ROOT / "data"))

LIVE_API = "https://business-api.tiktok.com/open_api/v1.3"
LIVE_AUTH = "https://business-api.tiktok.com/portal/auth"
SANDBOX_API = "https://sandbox-ads.tiktok.com/open_api/v1.3"
SANDBOX_AUTH = "https://sandbox-ads.tiktok.com/portal/auth"

# Máy chủ GitHub Pages từng được bản cũ dùng làm callback — bị cấm.
BANNED_REDIRECT_HOSTS = ("github.io", "githubusercontent.com", "pages.github.com")
SANDBOX_HOST = "sandbox-ads.tiktok.com"
LIVE_HOST = "business-api.tiktok.com"
MODES = ("mock", "sandbox", "live")
SUPPORT_CONTACT = "Zalo 0775434989"

# .env trong thư mục dữ liệu chỉ được đổi chế độ và thông số vận hành.
# Không được trỏ DB, khoá, host, API hay mở mock.
DATA_DIR_ENV_ALLOW = frozenset({
    "ADFLOW_MODE",
    "ADFLOW_PORT",
    "ADFLOW_MOCK_PORT",
    "ADFLOW_QPS",
    "ADFLOW_QPS_BACKOFF",
    "ADFLOW_STATUS_LAG",
    "ADFLOW_REQUEST_TIMEOUT",
    "ADFLOW_LATE_MARGIN",
    "ADFLOW_LATE_SWEEP_INTERVAL",
    "ADFLOW_LATE_RECONCILE_FOR",
    "ADFLOW_LATE_TAIL_FOR",
    "ADFLOW_MOCK_REQUEST_TTL",
    "ADFLOW_MOCK_SLOW_SECONDS",
    "ADFLOW_MOCK_DEDUPE",
    "ADFLOW_MOCK_GET_FAULT",
    "ADFLOW_MOCK_CREATE_TIME",
    "ADFLOW_MOCK_FILE_READ_40010",
    "ADFLOW_MOCK_TEMP_UPLOAD_404",
    "ADFLOW_MOCK_IMAGE_51004",
    "ADFLOW_MOCK_TOOL_404",
    "ADFLOW_MOCK_AD_BINDING_51004",
    "ADFLOW_TELEGRAM_BOT_TOKEN",
    "ADFLOW_TELEGRAM_CHAT_ID",
    "ADFLOW_TELEGRAM_SECRET",
    "ADFLOW_TELEGRAM_USER_IDS",
})


class ConfigError(RuntimeError):
    """Cấu hình không được phép khởi động."""


@dataclass
class Config:
    root: Path
    data_dir: Path
    db_path: Path
    host: str
    port: int
    mode: str  # mock | sandbox | live
    api_base: str
    auth_base: str
    file_base: str
    public_base: str
    app_id: str
    app_secret: str
    token_key_b64: str
    license_public_key_path: Path
    demo_license_path: Path
    cookie_secure: bool
    support_manual_code: bool
    open_mock: bool
    secret_key: str
    mock_port: int
    mode_from_env: bool = False

    @property
    def redirect_uri(self) -> str:
        return self.public_base.rstrip("/") + "/callback"


def targeting_static_path() -> Path:
    """JSON tĩnh đi cùng bản đóng gói, cạnh template và static trong resource root."""
    return resource_root() / "data" / "targeting_static.json"


def resource_root() -> Path:
    """Thư mục đọc. Bản PyInstaller onefile là sys._MEIPASS, không phải nơi ghi dữ liệu."""
    global ROOT, RESOURCE_ROOT
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", "") or ""
        path = Path(meipass) if meipass else Path(sys.executable).resolve().parent
    else:
        path = Path(__file__).resolve().parent
    ROOT = path
    RESOURCE_ROOT = path
    return path


def _primary_env_path() -> Path:
    """File .env cạnh chương trình. Bản đóng gói: cạnh file exe. Mã nguồn: cạnh appconfig.py."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / ".env"
    return resource_root() / ".env"


def _parse_env_file(path: Path) -> dict[str, str]:
    """Đọc KEY=VALUE. Không ghi log, để secret trong file không lọt ra logger."""
    if not path.is_file():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    parsed: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or not key.replace("_", "").isalnum() or key[0].isdigit():
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        parsed[key] = value
    return parsed


def resolve_data_dir() -> Path:
    """ADFLOW_DATA nếu có; bản đóng gói thì %LOCALAPPDATA%\\AdFlowPro\\data; mã nguồn thì data/ cạnh source."""
    global DATA_DIR
    if "ADFLOW_DATA" in os.environ:
        raw = os.environ["ADFLOW_DATA"]
    else:
        raw = _parse_env_file(_primary_env_path()).get("ADFLOW_DATA", "")
    text = (raw or "").strip()
    if text:
        path = Path(text)
    elif getattr(sys, "frozen", False) and sys.platform == "win32":
        local = (os.environ.get("LOCALAPPDATA") or "").strip() or str(Path.home() / "AppData" / "Local")
        path = Path(local) / "AdFlowPro" / "data"
    elif getattr(sys, "frozen", False) and sys.platform == "darwin":
        path = Path.home() / "Library" / "Application Support" / "AdFlowPro" / "data"
    elif getattr(sys, "frozen", False):
        path = Path.home() / ".local" / "share" / "AdFlowPro" / "data"
    else:
        path = resource_root() / "data"
    _ensure_data_dir_writable(path)
    DATA_DIR = path
    return path


_writable_dirs: set[str] = set()


def _ensure_data_dir_writable(path: Path) -> None:
    key = str(path)
    if key in _writable_dirs:
        return
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".adflow_write_probe"
        probe.write_bytes(b"")
        try:
            probe.unlink()
        except OSError:
            pass
    except OSError as exc:
        raise ConfigError(
            f"Không tạo hoặc ghi được thư mục dữ liệu {path}. Chọn thư mục khác bằng ADFLOW_DATA."
        ) from exc
    _writable_dirs.add(key)


def _filter_data_dir_env(parsed: dict[str, str]) -> dict[str, str]:
    kept: dict[str, str] = {}
    log = logging.getLogger("adflow")
    for key, value in parsed.items():
        if key in DATA_DIR_ENV_ALLOW:
            kept[key] = value
            continue
        log.warning("Bỏ qua %s trong .env của thư mục dữ liệu.", key)
    return kept


_dotenv_cache: tuple | None = None


def dotenv_map() -> dict[str, str]:
    """Ghép .env. File cạnh chương trình đè file trong DATA_DIR. Không đè biến môi trường thật."""
    global _dotenv_cache
    primary_path = _primary_env_path()
    data_path = resolve_data_dir() / ".env"
    stamp = []
    for path in (data_path, primary_path):
        try:
            stat = path.stat()
            stamp.append((str(path), stat.st_mtime_ns, stat.st_size))
        except OSError:
            stamp.append((str(path), None, None))
    key = tuple(stamp)
    if _dotenv_cache is not None and _dotenv_cache[0] == key:
        return dict(_dotenv_cache[1])
    merged = _filter_data_dir_env(_parse_env_file(data_path))
    merged.update(_parse_env_file(primary_path))
    _dotenv_cache = (key, merged)
    return dict(merged)


def env(name: str, default: str = "") -> str:
    """Biến môi trường thật thắng .env. Thiếu cả hai thì trả default."""
    if name in os.environ:
        return os.environ[name]
    return dotenv_map().get(name, default)


_number_notes: set[str] = set()


def note_number(name: str, message: str) -> None:
    """Cảnh báo một lần cho mỗi tên. Không ghi giá trị thô, vì ô nhập có thể dính secret."""
    if name in _number_notes:
        return
    _number_notes.add(name)
    logging.getLogger("adflow").warning("%s", message)


def parse_port(name: str, default: int) -> int:
    raw = (env(name, "") or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        note_number(name, f"Cổng {name} không hợp lệ, dùng {default}.")
        return default
    if value < 1 or value > 65535:
        note_number(name, f"Cổng {name} không hợp lệ, dùng {default}.")
        return default
    return value


def normalize_telegram_api(raw: str) -> str:
    """Chỉ https://api.telegram.org. URL khác bị bỏ, không ghi ra log."""
    text = (raw or "").strip()
    if not text:
        return "https://api.telegram.org"
    parsed = urlsplit(text)
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme == "https" and host == "api.telegram.org" and not parsed.username and parsed.port in (None, 443):
        return "https://api.telegram.org"
    note_number("ADFLOW_TELEGRAM_API", "Bỏ qua ADFLOW_TELEGRAM_API không hợp lệ, dùng https://api.telegram.org.")
    return "https://api.telegram.org"


def telegram_api_base() -> str:
    return normalize_telegram_api(env("ADFLOW_TELEGRAM_API", ""))


def safety_wait(name: str, default: float, mode: str) -> float:
    """Thời gian chờ an toàn. Mock được đặt số nhỏ. Sandbox và Live không được thấp hơn mặc định."""
    raw = (env(name, "") or "").strip()
    if not raw:
        return float(default)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        note_number(name, f"Bỏ qua {name} không hợp lệ, dùng {default:g}.")
        return float(default)
    if not math.isfinite(value):
        note_number(name, f"Bỏ qua {name} không hợp lệ, dùng {default:g}.")
        return float(default)
    if normalize_mode(mode or "", "mock") != "mock":
        if value < default:
            note_number(name, f"Chỉnh {name} về {default:g} vì chế độ không phải mock.")
            return float(default)
        if value > 3600:
            note_number(name, f"Chỉnh {name} về 3600.")
            return 3600.0
        return value
    if value < 0:
        note_number(name, f"Bỏ qua {name} không hợp lệ, dùng {default:g}.")
        return float(default)
    if value > 3600:
        note_number(name, f"Chỉnh {name} về 3600.")
        return 3600.0
    return value


_bound_config = None


def bind_runtime_config(config) -> None:
    """App đang chạy. effective_mode() đọc config.mode, gồm cả chuyển nóng."""
    global _bound_config
    _bound_config = config


def explicit_mode() -> str | None:
    """ADFLOW_MODE trong môi trường, rồi .env cạnh chương trình, rồi .env thư mục dữ liệu."""
    if "ADFLOW_MODE" in os.environ:
        return normalize_mode(os.environ["ADFLOW_MODE"], "mock")
    raw = (dotenv_map().get("ADFLOW_MODE") or "").strip()
    if not raw:
        return None
    return normalize_mode(raw, "mock")


def _preferred_mode_from_disk() -> str:
    try:
        import sqlite3

        data = resolve_data_dir()
        db = Path(env("ADFLOW_DB", str(data / "adflow.db")))
        if not db.is_file():
            return ""
        conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
        try:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", ("preferred_mode",)).fetchone()
        finally:
            conn.close()
    except Exception:
        return ""
    text = str((row[0] if row else "") or "").strip().lower()
    return text if text in MODES else ""


def effective_mode() -> str:
    """Một chỗ: app đang chạy dùng mode đã chốt; chưa chạy thì env > .env > preferred > mock."""
    if _bound_config is not None:
        return normalize_mode(getattr(_bound_config, "mode", "") or "", "mock")
    explicit = explicit_mode()
    if explicit:
        return explicit
    saved = _preferred_mode_from_disk()
    return saved or "mock"


def normalize_mode(raw: str, fallback: str = "mock") -> str:
    """Một chỗ so sánh chế độ: hoa/thường và khoảng trắng đều về mock, sandbox hoặc live."""
    text = (raw or "").strip().lower()
    if text not in MODES:
        fallback_text = (fallback or "").strip().lower()
        text = fallback_text if fallback_text in MODES else "mock"
    if text == "sandbox" and release_build():
        return "mock"
    return text


def apply_config_mode(config: Config, mode: str) -> None:
    """Gán mode và host tương ứng. Không đọc lại biến môi trường."""
    selected = normalize_mode(mode, "mock")
    config.mode = selected
    if selected == "mock":
        config.api_base = f"http://127.0.0.1:{config.mock_port}/open_api/v1.3"
        config.auth_base = f"http://127.0.0.1:{config.mock_port}"
        config.file_base = config.api_base
    elif selected == "sandbox":
        config.api_base = SANDBOX_API
        config.auth_base = SANDBOX_AUTH
        config.file_base = SANDBOX_API
    else:
        config.api_base = LIVE_API
        config.auth_base = LIVE_AUTH
        config.file_base = LIVE_API
    config.api_base = config.api_base.rstrip("/")
    config.auth_base = config.auth_base.rstrip("/")
    config.file_base = config.file_base.rstrip("/")


def load_config() -> Config:
    resources = resource_root()
    data_dir = resolve_data_dir()
    file_env = dotenv_map()

    def pick(name: str, default: str = "") -> str:
        if name in os.environ:
            return os.environ[name]
        return file_env.get(name, default)

    chosen = explicit_mode()
    mode_from_env = chosen is not None
    mode = chosen or ("live" if release_build() else "mock")
    port = parse_port("ADFLOW_PORT", 8765)
    host = pick("ADFLOW_HOST", "127.0.0.1")
    public_base = pick("ADFLOW_PUBLIC_BASE", f"http://localhost:{port}")
    mock_port = parse_port("ADFLOW_MOCK_PORT", 8091)
    if mode == "mock":
        # Mock không được trỏ ra API bên ngoài. Bỏ qua ADFLOW_API_BASE / ADFLOW_AUTH_BASE.
        api_base = f"http://127.0.0.1:{mock_port}/open_api/v1.3"
        auth_base = f"http://127.0.0.1:{mock_port}"
        file_base = api_base
    elif mode == "sandbox":
        api_base = _allowlisted_base(pick("ADFLOW_API_BASE", SANDBOX_API), SANDBOX_HOST, "ADFLOW_API_BASE", SANDBOX_API)
        auth_base = _allowlisted_base(pick("ADFLOW_AUTH_BASE", SANDBOX_AUTH), SANDBOX_HOST, "ADFLOW_AUTH_BASE", SANDBOX_AUTH)
        # Token Sandbox bị business-api từ chối (40105). Mọi file call ở lại sandbox-ads.
        file_base = api_base
    else:
        api_base = _allowlisted_base(pick("ADFLOW_API_BASE", LIVE_API), LIVE_HOST, "ADFLOW_API_BASE", LIVE_API)
        auth_base = _allowlisted_base(pick("ADFLOW_AUTH_BASE", LIVE_AUTH), LIVE_HOST, "ADFLOW_AUTH_BASE", LIVE_AUTH)
        file_base = api_base
    secret = pick("ADFLOW_SECRET_KEY", "")
    if not secret:
        key_file = data_dir / "flask_secret"
        if key_file.exists():
            raw = key_file.read_text(encoding="utf-8").strip()
            if not raw.startswith("enc:"):
                secret = raw
    return Config(
        root=resources,
        data_dir=data_dir,
        db_path=Path(pick("ADFLOW_DB", str(data_dir / "adflow.db"))),
        host=host,
        port=port,
        mode=mode,
        api_base=api_base.rstrip("/"),
        auth_base=auth_base.rstrip("/"),
        file_base=file_base.rstrip("/"),
        public_base=public_base.rstrip("/"),
        app_id=pick("ADFLOW_APP_ID", ""),
        app_secret=pick("ADFLOW_APP_SECRET", ""),
        token_key_b64=pick("ADFLOW_TOKEN_KEY", ""),
        license_public_key_path=Path(pick("ADFLOW_LICENSE_PUBLIC_KEY", str(resources / "keys" / "prod_public.pem"))),
        demo_license_path=Path(pick("ADFLOW_DEMO_LICENSE", str(resources / "keys" / "demo-ai.adflow"))),
        cookie_secure=pick("ADFLOW_COOKIE_SECURE", "0") == "1",
        support_manual_code=pick("ADFLOW_SUPPORT", "0") == "1",
        open_mock=pick("ADFLOW_OPEN_MOCK", "1") == "1" and host in ("127.0.0.1", "localhost", "::1"),
        secret_key=secret,
        mock_port=mock_port,
        mode_from_env=mode_from_env,
    )


def _allowlisted_base(raw: str, allowed_host: str, env_name: str, fallback: str) -> str:
    """Chuẩn hoá host (chữ thường, bỏ chấm cuối và cổng 443) rồi so allowlist.

    Giá trị trả về là URL đã chuẩn hoá. Request và log dùng host này, không dùng chuỗi gốc.
    """
    text = (raw or "").strip() or fallback
    parsed = urlsplit(text)
    scheme = (parsed.scheme or "").lower()
    try:
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError as exc:
        raise ConfigError(f"{env_name} cổng không hợp lệ.") from exc
    if scheme != "https" or parsed.username or parsed.password:
        raise ConfigError(f"{env_name} chỉ được là https không kèm userinfo.")
    if port not in (None, 443):
        raise ConfigError(f"{env_name} chỉ được trỏ {allowed_host}. Đang trỏ {host}:{port}.")
    if host != allowed_host:
        raise ConfigError(f"{env_name} chỉ được trỏ {allowed_host}. Đang trỏ {host or 'URL không hợp lệ'}.")
    path = (parsed.path or "").rstrip("/")
    return f"https://{host}{path}"


def assert_safe_redirect(uri: str) -> None:
    """Callback trên máy này: 127.0.0.1, localhost hoặc ::1.

    Host khác chỉ được khi ADFLOW_ALLOW_PUBLIC_REDIRECT=1. GitHub Pages vẫn bị cấm.
    """
    parsed = urlsplit(uri)
    host = (parsed.hostname or "").lower()
    if any(host == banned or host.endswith("." + banned) for banned in BANNED_REDIRECT_HOSTS):
        raise ValueError("Redirect URI trỏ tới GitHub Pages không còn được phép. Dùng callback trên máy này.")
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Redirect URI phải là http hoặc https.")
    if not parsed.path.endswith("/callback"):
        raise ValueError("Redirect URI phải kết thúc bằng /callback.")
    if host not in {"127.0.0.1", "localhost", "::1"} and env("ADFLOW_ALLOW_PUBLIC_REDIRECT", "") != "1":
        raise ValueError("Redirect URI phải trỏ về máy này (localhost).")


# Bản release chỉ nhận đúng URL này. File khoá công khai do operator thêm sau, không có khoá riêng trong repo.
DEFAULT_BROKER_URL = "https://adflow-broker.adflowpro.workers.dev"
DEFAULT_BROKER_REDIRECT_URI = "https://adflow-broker.adflowpro.workers.dev/oauth/callback"
BROKER_URL_ALLOWLIST = frozenset({DEFAULT_BROKER_URL})
# Máy chủ tài khoản (đăng ký/đăng nhập email, cấp gói, báo lỗi, bản mới). TikTok vẫn qua DEFAULT_BROKER_URL.
# V2 (đã chốt) dùng adflow-account-v2; V3 làm mới hoàn toàn với máy chủ riêng adflow-account-v3.
DEFAULT_ACCOUNT_URL = "https://adflow-account-v3.adflowpro.workers.dev"
# Bản Mac có máy chủ tài khoản riêng (khách Mac đăng ký riêng, không lẫn với V2/V3 Windows).
MAC_ACCOUNT_URL = "https://adflow-account-mac.adflowpro.workers.dev"


def default_account_url() -> str:
    return MAC_ACCOUNT_URL if sys.platform == "darwin" else DEFAULT_ACCOUNT_URL

_HOST_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def release_build() -> bool:
    """Exe đóng gói. Bản nguồn và pytest là dev/test."""
    return bool(getattr(sys, "frozen", False))


def broker_override_allowed() -> bool:
    """Khoá và URL loopback chỉ được ghi đè khi mock hoặc đang chạy pytest."""
    if release_build():
        return False
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    return effective_mode() == "mock"


def normalize_broker_url(raw: str, *, allow_loopback: bool = False) -> str:
    """Chỉ https://*.workers.dev. Mock/test thêm http://127.0.0.1:<port>. URL sai thì bỏ và cảnh báo."""
    text = (raw or "").strip()
    if not text:
        return ""
    parsed = urlsplit(text)
    if parsed.username or parsed.password or parsed.query or parsed.fragment or (parsed.path or "") not in ("", "/"):
        note_number("ADFLOW_BROKER_URL", "Bỏ qua ADFLOW_BROKER_URL không hợp lệ.")
        return ""
    try:
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError:
        note_number("ADFLOW_BROKER_URL", "Bỏ qua ADFLOW_BROKER_URL không hợp lệ.")
        return ""
    if host.endswith("."):
        note_number("ADFLOW_BROKER_URL", "Bỏ qua ADFLOW_BROKER_URL không hợp lệ.")
        return ""
    labels = host.split(".") if host else []
    if not labels or any(not _HOST_LABEL.match(label) for label in labels):
        note_number("ADFLOW_BROKER_URL", "Bỏ qua ADFLOW_BROKER_URL không hợp lệ.")
        return ""
    scheme = (parsed.scheme or "").lower()
    if scheme == "https" and len(labels) >= 3 and labels[-2:] == ["workers", "dev"] and port in (None, 443):
        return f"https://{host}"
    if allow_loopback and scheme == "http" and host == "127.0.0.1" and port and 1 <= port <= 65535:
        return f"http://127.0.0.1:{port}"
    note_number("ADFLOW_BROKER_URL", "Bỏ qua ADFLOW_BROKER_URL không hợp lệ.")
    return ""


def account_url() -> str:
    """Máy chủ tài khoản V2. Release luôn trỏ DEFAULT_ACCOUNT_URL; dev/test nhận ADFLOW_ACCOUNT_URL."""
    raw = (env("ADFLOW_ACCOUNT_URL", "") or "").strip().rstrip("/")
    if release_build() or not raw:
        return default_account_url()
    return normalize_broker_url(raw, allow_loopback=broker_override_allowed()) or default_account_url()


def track_url() -> str:
    """Máy chủ tracking. Trống = tính năng ẩn hoàn toàn. App gửi giấy phép tới đây nên chỉ nhận https."""
    raw = (env("ADFLOW_TRACK_URL", "") or "").strip().rstrip("/")
    if re.fullmatch(r"https://[A-Za-z0-9.-]+", raw):
        return raw
    return raw if broker_override_allowed() and re.fullmatch(r"http://127\.0\.0\.1:\d+", raw) else ""


def broker_url() -> str:
    """Release luôn trỏ workers.dev chính. Dev/test mới nhận ADFLOW_BROKER_URL."""
    raw = (env("ADFLOW_BROKER_URL", "") or "").strip().rstrip("/")
    if release_build():
        if raw in BROKER_URL_ALLOWLIST:
            return raw
        return DEFAULT_BROKER_URL
    if not raw:
        return DEFAULT_BROKER_URL
    return normalize_broker_url(raw, allow_loopback=broker_override_allowed())


def broker_public_key_path() -> Path:
    return resource_root() / "keys" / "broker_public.pem"


BROKER_PUBLIC_KEY_PEM = ""


def broker_public_key_pem() -> str:
    """Đọc keys/broker_public.pem. Trong mock/test, ADFLOW_BROKER_PUBLIC_KEY ghi đè file."""
    global BROKER_PUBLIC_KEY_PEM
    if broker_override_allowed():
        override = (env("ADFLOW_BROKER_PUBLIC_KEY") or "").strip()
        if override:
            BROKER_PUBLIC_KEY_PEM = override
            return override
    path = broker_public_key_path()
    if path.is_file():
        text = path.read_text(encoding="utf-8").strip()
        if text:
            BROKER_PUBLIC_KEY_PEM = text
            return text
    BROKER_PUBLIC_KEY_PEM = ""
    return ""


def effective_oauth_mode(stored: str) -> str:
    """Bản đóng gói mặc định broker khi đã có khoá. Dev/test mặc định byo. Không có khoá thì luôn byo."""
    chosen = (stored or "").strip().lower()
    if not chosen:
        chosen = "broker" if release_build() and broker_public_key_pem() else "byo"
    if chosen != "broker":
        return "byo"
    if not broker_public_key_pem():
        return "byo"
    return "broker"


def broker_ready() -> bool:
    return bool(broker_public_key_pem()) and bool(broker_url())
