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


def message_box(text: str, *, error: bool = False, yes_no: bool = False) -> bool:
    """Hộp thoại Windows. Trả True khi bấm OK/Yes. Ngoài Windows chỉ ghi nhật ký."""
    log.info("message_box: %s", text.replace("\n", " | "))
    if not _windows():
        return True
    import ctypes

    flags = (0x10 if error else (0x30 if yes_no else 0x40)) | (0x4 if yes_no else 0x0) | 0x10000 | 0x40000
    result = ctypes.windll.user32.MessageBoxW(None, text, APP_TITLE, flags)
    return result in (1, 6)


def acquire_single_instance():
    """Handle mutex nếu đây là AdFlow đầu tiên; None nếu AdFlow đã mở. Giữ handle tới lúc thoát."""
    if not _windows():
        return True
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


def run_window(url: str, data_dir: Path, store) -> None:
    import webview

    webview.settings["ALLOW_DOWNLOADS"] = True
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    window = webview.create_window(
        APP_TITLE,
        url,
        js_api=DesktopApi(),
        width=1440,
        height=900,
        min_size=(1024, 680),
        text_select=True,
    )
    window.events.closing += closing_guard(store)
    storage = data_dir / "webview"
    storage.mkdir(parents=True, exist_ok=True)
    webview.start(gui="edgechromium", private_mode=False, storage_path=str(storage), debug=False)


def run_browser_fallback(url: str) -> None:
    webbrowser.open(url)
    message_box(
        "Máy này chưa có Microsoft Edge WebView2 nên AdFlow mở trong trình duyệt.\n\n"
        f"Muốn dùng cửa sổ riêng, cài WebView2 miễn phí của Microsoft:\n{WEBVIEW2_DOWNLOAD}\n\n"
        "Giữ hộp thoại này. Bấm OK khi muốn thoát AdFlow."
    )


def main(argv: list[str] | None = None) -> int:
    from appconfig import release_build, resolve_data_dir

    data_dir = resolve_data_dir()
    log_path = data_dir / "logs" / "adflow.log"
    if release_build():
        log_path = setup_logging(data_dir / "logs")
    log.info("AdFlow desktop khởi động, dữ liệu: %s", data_dir)

    lock = acquire_single_instance()
    if lock is None:
        if not focus_existing_window():
            message_box("AdFlow Pro đang mở hoặc đang khởi động. Chờ vài giây rồi xem trên thanh tác vụ.")
        return 0

    try:
        from app import prepare_server

        app, config = prepare_server(argv)
    except SystemExit as exc:
        if exc.code:
            message_box(f"AdFlow không khởi động được.\n\nChi tiết lỗi trong:\n{log_path}", error=True)
        return int(exc.code or 0) if isinstance(exc.code, int) else 1
    except Exception:
        log.exception("prepare_server")
        message_box(f"AdFlow không khởi động được.\n\nChi tiết lỗi trong:\n{log_path}", error=True)
        return 1

    try:
        server = ServerThread(app, config.host, config.port)
    except OSError:
        log.exception("bind port")
        message_box(
            f"Cổng {config.port} đang bị chương trình khác dùng.\n\n"
            "Thường là AdFlow bản cũ (cửa sổ màu đen) vẫn còn mở. Hãy đóng nó rồi mở lại AdFlow Pro.",
            error=True,
        )
        return 1
    server.start()
    if not wait_healthy(config.port):
        log.error("healthz không phản hồi")

    url = f"{config.public_base}/"
    store = app.extensions["adflow"]["store"]
    try:
        if webview2_ready():
            run_window(url, data_dir, store)
        else:
            run_browser_fallback(url)
    except Exception:
        log.exception("webview")
        run_browser_fallback(url)
    finally:
        server.stop()
        log.info("AdFlow desktop thoát")
    return 0


if __name__ == "__main__":
    code = main()
    if getattr(sys, "frozen", False):
        logging.shutdown()
        # Luồng nền (đọc Pixel song song…) không được giữ tiến trình sống khi cửa sổ đã đóng,
        # nếu không lần mở sau sẽ báo «đang mở» mà không thấy cửa sổ.
        os._exit(code)
    sys.exit(code)
