"""AdFlow Pro bản desktop: cửa sổ riêng (Microsoft Edge WebView2), không có cửa sổ command.

- Mỗi máy (mỗi người dùng Windows) chỉ mở một AdFlow. Mở lần hai thì đưa cửa sổ cũ lên trước.
- Máy chủ Flask chạy trong luồng nền ở cổng cũ (8765) để giữ nguyên link kết nối TikTok.
- Nhật ký ghi vào <thư mục dữ liệu>/logs/adflow.log (bản đóng gói không có console).
- Máy thiếu WebView2 thì mở AdFlow trong trình duyệt như bản cũ.
"""
from __future__ import annotations

import logging
import os
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

APP_TITLE = "AdFlow Pro"
MUTEX_NAME = "Local\\AdFlowPro.SingleInstance"
ERROR_ALREADY_EXISTS = 183
LOG_MAX_BYTES = 5 * 1024 * 1024
WEBVIEW2_DOWNLOAD = "https://go.microsoft.com/fwlink/p/?LinkId=2124703"
MAX_EXTERNAL_URL = 8192

log = logging.getLogger("adflow.desktop")


def _windows() -> bool:
    return sys.platform == "win32"


def _mac() -> bool:
    return sys.platform == "darwin"


def ensure_ca_bundle() -> str:
    """macOS: Python đóng gói không đọc kho chứng chỉ của máy → mọi HTTPS lỗi CERTIFICATE_VERIFY_FAILED.
    Trỏ SSL_CERT_FILE vào bộ chứng chỉ certifi đi kèm. Windows/Linux giữ nguyên. Trả về đường dẫn đã đặt."""
    if not _mac() or os.environ.get("SSL_CERT_FILE"):
        return ""
    try:
        import certifi

        path = certifi.where()
    except Exception:
        return ""
    if path and os.path.isfile(path):
        os.environ["SSL_CERT_FILE"] = path
        return path
    return ""


def _osascript(script: str) -> str:
    import subprocess

    try:
        done = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=600)
        return (done.stdout or "").strip()
    except Exception:
        log.exception("osascript")
        return ""


def _applescript_text(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def message_box(text: str, *, error: bool = False, yes_no: bool = False) -> bool:
    """Hộp thoại Windows. Trả True khi bấm OK/Yes. Ngoài Windows chỉ ghi nhật ký."""
    log.info("message_box: %s", text.replace("\n", " | "))
    if _mac():
        buttons = '{"Không", "Có"}' if yes_no else '{"OK"}'
        default = '"Có"' if yes_no else '"OK"'
        icon = "stop" if error else ("caution" if yes_no else "note")
        answer = _osascript(
            f"display dialog {_applescript_text(text)} with title {_applescript_text(APP_TITLE)} "
            f"buttons {buttons} default button {default} with icon {icon}"
        )
        return (not yes_no) or answer.endswith(":Có")
    if not _windows():
        return True
    import ctypes

    flags = (0x10 if error else (0x30 if yes_no else 0x40)) | (0x4 if yes_no else 0x0) | 0x10000 | 0x40000
    result = ctypes.windll.user32.MessageBoxW(None, text, APP_TITLE, flags)
    return result in (1, 6)


def acquire_single_instance(lock_dir: Path | None = None):
    """Handle mutex (Windows) / file khoá (macOS) nếu đây là AdFlow đầu tiên; None nếu AdFlow đã mở.
    Giữ giá trị trả về tới lúc thoát."""
    if not _windows():
        if lock_dir is None:
            return True
        import fcntl

        lock_dir.mkdir(parents=True, exist_ok=True)
        handle = open(lock_dir / "adflow.lock", "a+")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return None
        return handle
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle:
        return True  # không tạo được mutex thì vẫn cho chạy; cổng 8765 sẽ chặn bản thứ hai
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None
    return handle


def focus_existing_window() -> bool:
    if _mac():
        _osascript(f"tell application {_applescript_text(APP_TITLE)} to activate")
        return True
    if not _windows():
        return False
    import ctypes

    user32 = ctypes.windll.user32
    hwnd = user32.FindWindowW(None, APP_TITLE)
    if not hwnd:
        return False
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    user32.SetForegroundWindow(hwnd)
    return True


def setup_logging(log_dir: Path) -> Path:
    """Bản không console: stdout/stderr là None. Ghi hết vào file để còn xem lỗi trên máy khách."""
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / "adflow.log"
    try:
        if path.exists() and path.stat().st_size > LOG_MAX_BYTES:
            os.replace(path, log_dir / "adflow.log.1")
    except OSError:
        pass
    stream = open(path, "a", encoding="utf-8", errors="replace", buffering=1)
    sys.stdout = stream
    sys.stderr = stream
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.StreamHandler(stream)],
        force=True,
    )
    return path


class DesktopApi:
    """Hàm JavaScript gọi được qua window.pywebview.api. Chỉ mở link https bằng trình duyệt máy."""

    def open_external(self, url) -> bool:
        if not isinstance(url, str) or not url.startswith("https://") or len(url) > MAX_EXTERNAL_URL:
            return False
        if any(ch in url for ch in "\r\n\t \"'<>"):
            return False
        try:
            return bool(webbrowser.open(url))
        except Exception:
            log.exception("open_external")
            return False


class ServerThread(threading.Thread):
    def __init__(self, app, host: str, port: int):
        super().__init__(name="adflow-http", daemon=True)
        from werkzeug.serving import make_server

        try:
            self.server = make_server(host, port, app, threaded=True)
        except SystemExit as exc:  # werkzeug báo cổng bận bằng sys.exit(1)
            raise OSError(f"cổng {port} đang bận") from exc

    def run(self) -> None:
        self.server.serve_forever()

    def stop(self) -> None:
        try:
            self.server.shutdown()
        except Exception:
            log.exception("server shutdown")


def wait_healthy(port: int, timeout: float = 20.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=0.5):
                return True
        except Exception:
            time.sleep(0.1)
    return False


def closing_guard(store):
    """Trả False (không đóng) nếu đang tạo/sửa quảng cáo và người dùng chọn ở lại."""

    def on_closing():
        try:
            busy = bool(store.launch_work_active())
        except Exception:
            log.exception("launch_work_active")
            busy = False
        if not busy:
            return True
        return message_box(
            "AdFlow đang tạo hoặc sửa quảng cáo.\n\n"
            "Thoát bây giờ sẽ dừng giữa chừng. Lần mở sau AdFlow sẽ kiểm tra lại những mục đang dở.\n\n"
            "Vẫn thoát AdFlow?",
            yes_no=True,
        )

    return on_closing


def webview2_ready() -> bool:
    if not _windows():
        return True
    try:
        from webview.platforms.winforms import _is_chromium

        return bool(_is_chromium())
    except Exception:
        log.exception("webview2 check")
        return False


SPLASH_HTML = """<!doctype html><html lang="vi"><head><meta charset="utf-8"><style>
html,body{height:100%;margin:0;font:15px/1.5 "Segoe UI",system-ui,-apple-system,sans-serif;background:#F3F4F6;color:#161823}
.box{height:100%;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:14px}
.logo{font-size:30px;font-weight:700}.logo span{color:#FE2C55}
.spin{width:34px;height:34px;border:3px solid #E5E7EB;border-top-color:#FE2C55;border-radius:50%;animation:s .8s linear infinite}
@keyframes s{to{transform:rotate(360deg)}}.muted{color:#6B7280;font-size:13px;max-width:440px;text-align:center}
.err{color:#B91C1C;max-width:520px;text-align:center;white-space:pre-line}</style></head><body><div class="box">
<div class="logo">Ad<span>Flow</span> Pro</div>__BODY__</div></body></html>"""

LOADING_BODY = (
    '<div class="spin" role="status" aria-label="Đang khởi động"></div><div>Đang khởi động AdFlow Pro…</div>'
    '<div class="muted">Lần đầu mở sau khi bật máy có thể mất 30–60 giây. Không cần bấm mở lại.</div>'
)


def splash_html(error: str = "") -> str:
    import html as _html

    if error:
        body = (
            f'<div class="err" role="alert">{_html.escape(error)}</div>'
            '<div class="muted">Đóng cửa sổ này rồi mở lại AdFlow Pro.</div>'
        )
    else:
        body = LOADING_BODY
    return SPLASH_HTML.replace("__BODY__", body)


class BootError(Exception):
    pass


def _make_window(url: str | None = None, html: str | None = None):
    import webview

    webview.settings["ALLOW_DOWNLOADS"] = True
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    return webview.create_window(
        APP_TITLE,
        url=url,
        html=html,
        js_api=DesktopApi(),
        width=1440,
        height=900,
        min_size=(1024, 680),
        text_select=True,
    )


def _start_webview(data_dir: Path, func=None) -> None:
    import webview

    storage = data_dir / "webview"
    storage.mkdir(parents=True, exist_ok=True)
    gui = "edgechromium" if _windows() else None  # macOS: WebKit (Safari) có sẵn trong máy
    kwargs = dict(gui=gui, private_mode=False, storage_path=str(storage), debug=False)
    if func is None:
        webview.start(**kwargs)
    else:
        webview.start(func, **kwargs)


def boot_backend(argv, log_path: Path):
    """Nạp app + mở cổng. Trả (app, config, server) hoặc ném BootError kèm câu báo tiếng Việt."""
    started = time.time()
    fail = f"AdFlow không khởi động được.\n\nChi tiết lỗi trong:\n{log_path}"
    try:
        from app import prepare_server

        app, config = prepare_server(argv)
    except SystemExit as exc:
        raise BootError(fail) from exc
    except Exception as exc:
        log.exception("prepare_server")
        raise BootError(fail) from exc
    log.info("nạp app xong sau %.1fs", time.time() - started)
    try:
        server = ServerThread(app, config.host, config.port)
    except OSError as exc:
        log.exception("bind port")
        old = "cửa sổ màu đen" if _windows() else "cửa sổ Terminal"
        raise BootError(
            f"Cổng {config.port} đang bị chương trình khác dùng.\n\n"
            f"Thường là AdFlow bản cũ ({old}) vẫn còn mở. Hãy đóng nó rồi mở lại AdFlow Pro."
        ) from exc
    server.start()
    if not wait_healthy(config.port):
        log.error("healthz không phản hồi")
    log.info("máy chủ sẵn sàng sau %.1fs", time.time() - started)
    return app, config, server


def run_with_splash(argv, data_dir: Path, log_path: Path) -> None:
    """Hiện cửa sổ «Đang khởi động…» ngay, nạp app ở luồng nền rồi chuyển sang giao diện chính.

    Lỗi thật 28/11: máy vừa bật, nạp app mất ~40 giây mà không có cửa sổ nào → người dùng tưởng app hỏng.
    """
    state: dict = {}
    window = _make_window(html=splash_html())

    def on_closing():
        store = state.get("store")
        return closing_guard(store)() if store is not None else True

    window.events.closing += on_closing

    def boot():
        try:
            app, config, server = boot_backend(argv, log_path)
        except BootError as exc:
            window.load_html(splash_html(str(exc)))
            return
        state.update(server=server, store=app.extensions["adflow"]["store"])
        window.load_url(f"{config.public_base}/")

    try:
        _start_webview(data_dir, boot)
    finally:
        server = state.get("server")
        if server is not None:
            server.stop()


def run_browser_fallback(url: str) -> None:
    webbrowser.open(url)
    message_box(
        "Máy này chưa có Microsoft Edge WebView2 nên AdFlow mở trong trình duyệt.\n\n"
        f"Muốn dùng cửa sổ riêng, cài WebView2 miễn phí của Microsoft:\n{WEBVIEW2_DOWNLOAD}\n\n"
        "Giữ hộp thoại này. Bấm OK khi muốn thoát AdFlow."
    )


def main(argv: list[str] | None = None) -> int:
    from appconfig import release_build, resolve_data_dir

    ca_file = ensure_ca_bundle()
    data_dir = resolve_data_dir()
    log_path = data_dir / "logs" / "adflow.log"
    if release_build():
        log_path = setup_logging(data_dir / "logs")
    log.info("AdFlow desktop khởi động, dữ liệu: %s", data_dir)

    lock = acquire_single_instance(None if _windows() else data_dir)
    if lock is None:
        if not focus_existing_window():
            message_box("AdFlow Pro đang mở hoặc đang khởi động. Chờ vài giây rồi xem trên thanh tác vụ.")
        return 0

    if os.environ.get("ADFLOW_SMOKE_TEST") == "1":
        # Kiểm tra gói build (CI): nạp đủ app + thư viện cửa sổ rồi thoát, không mở cổng/cửa sổ.
        import importlib

        try:
            from app import prepare_server

            prepare_server(argv)
            import webview  # noqa: F401

            if _mac():
                importlib.import_module("webview.platforms.cocoa")
                # Gọi thật máy chủ tài khoản qua HTTPS: bắt lỗi thiếu chứng chỉ ngay lúc build.
                from appconfig import account_url

                log.info("CA bundle: %s", ca_file or "(hệ thống)")
                import urllib.error

                try:
                    with urllib.request.urlopen(account_url() + "/app/latest", timeout=20) as resp:
                        status = resp.status
                except urllib.error.HTTPError as exc:  # có trả lời HTTP = TLS đã thông
                    status = exc.code
                log.info("SMOKE TLS OK %s", status)
            elif _windows():
                importlib.import_module("webview.platforms.winforms")
        except BaseException:
            log.exception("smoke")
            return 1
        log.info("SMOKE OK %s", sys.platform)
        return 0

    try:
        if webview2_ready():
            run_with_splash(argv, data_dir, log_path)
        else:
            _run_in_browser(argv, log_path)
    except Exception:
        log.exception("webview")
        message_box(f"AdFlow gặp lỗi khi mở cửa sổ.\n\nChi tiết lỗi trong:\n{log_path}", error=True)
        return 1
    finally:
        log.info("AdFlow desktop thoát")
    return 0


def _run_in_browser(argv, log_path: Path) -> None:
    try:
        _app, config, server = boot_backend(argv, log_path)
    except BootError as exc:
        message_box(str(exc), error=True)
        return
    try:
        run_browser_fallback(f"{config.public_base}/")
    finally:
        server.stop()


if __name__ == "__main__":
    code = main()
    if getattr(sys, "frozen", False):
        logging.shutdown()
        # Luồng nền (đọc Pixel song song…) không được giữ tiến trình sống khi cửa sổ đã đóng,
        # nếu không lần mở sau sẽ báo «đang mở» mà không thấy cửa sổ.
        os._exit(code)
    sys.exit(code)
