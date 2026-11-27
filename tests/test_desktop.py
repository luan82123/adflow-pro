"""Bản desktop: cửa sổ WebView2 mở đăng nhập TikTok bằng trình duyệt máy, không console, một phiên."""

from __future__ import annotations

import json
import socket
import time
from pathlib import Path

import app as app_module
import desktop
from tests.test_broker_mode import _csrf, _ready


def test_open_external_only_opens_plain_https(monkeypatch):
    opened = []
    monkeypatch.setattr(desktop.webbrowser, "open", lambda url: opened.append(url) or True)
    api = desktop.DesktopApi()
    assert api.open_external("https://business-api.tiktok.com/portal/auth?app_id=1&state=x") is True
    for bad in (
        "http://evil.test/",
        "javascript:alert(1)",
        "file:///C:/Windows/System32/calc.exe",
        "https://a.test/\r\nx",
        'https://a.test/"onload',
        "https://" + "a" * 9000,
        None,
        123,
    ):
        assert api.open_external(bad) is False
    assert opened == ["https://business-api.tiktok.com/portal/auth?app_id=1&state=x"]


def test_api_object_exposes_only_open_external():
    public = [name for name in dir(desktop.DesktopApi()) if not name.startswith("_")]
    assert public == ["open_external"]


class _Store:
    def __init__(self, busy):
        self.busy = busy

    def launch_work_active(self):
        if isinstance(self.busy, Exception):
            raise self.busy
        return self.busy


def test_closing_asks_only_while_ads_are_being_written(monkeypatch):
    asked = []
    monkeypatch.setattr(desktop, "message_box", lambda text, **kw: asked.append(kw) or False)
    assert desktop.closing_guard(_Store(False))() is True
    assert asked == []
    assert desktop.closing_guard(_Store(True))() is False
    assert asked == [{"yes_no": True}]
    # Lỗi đọc trạng thái không được khoá cửa sổ.
    assert desktop.closing_guard(_Store(RuntimeError("db")))() is True


def test_log_file_rotates_and_captures_stdout(tmp_path, monkeypatch):
    import logging
    import sys

    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "adflow.log").write_bytes(b"x" * (desktop.LOG_MAX_BYTES + 1))
    monkeypatch.setattr(sys, "stdout", sys.stdout)
    monkeypatch.setattr(sys, "stderr", sys.stderr)
    root_handlers = list(logging.getLogger().handlers)
    try:
        path = desktop.setup_logging(logs)
        print("xin chào")
        sys.stdout.flush()
        assert (logs / "adflow.log.1").stat().st_size == desktop.LOG_MAX_BYTES + 1
        assert "xin chào" in path.read_text(encoding="utf-8")
    finally:
        stream = sys.stdout
        logging.getLogger().handlers[:] = root_handlers
        stream.close()


def test_server_thread_serves_healthz_and_stops(app):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = desktop.ServerThread(app, "127.0.0.1", port)
    server.start()
    try:
        assert desktop.wait_healthy(port, timeout=5)
    finally:
        server.stop()
    server.join(timeout=5)
    assert not server.is_alive()


def test_second_server_on_same_port_fails_fast(app):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    port = sock.getsockname()[1]
    try:
        try:
            desktop.ServerThread(app, "127.0.0.1", port)
        except OSError:
            pass
        else:
            raise AssertionError("cổng bận phải báo OSError để hiện hộp thoại")
    finally:
        sock.close()


def test_every_page_loads_the_desktop_script(client):
    page = client.get("/login").get_data(as_text=True)
    assert "/static/js/af-desktop.js" in page
    script = (Path(app_module.__file__).parent / "static" / "js" / "af-desktop.js").read_text(encoding="utf-8")
    assert "/api/desktop/auth-url" in script and "open_external" in script


def test_auth_url_requires_csrf(app, client, monkeypatch):
    _ready(monkeypatch, client, app)
    assert client.post("/api/desktop/auth-url", json={}).status_code == 400


def test_byo_mode_stays_inside_the_window(app, client):
    token = _csrf(client)
    data = client.post("/api/desktop/auth-url", json={}, headers={"X-CSRF-Token": token}).get_json()
    assert data["ok"] is False
    assert data["navigate"] in ("/auth", "/login/tiktok")


def test_broker_login_url_goes_to_the_system_browser_and_status_reports_finish(app, client, monkeypatch):
    store, _iid, behavior, _signing = _ready(monkeypatch, client, app)
    real_start = app_module.broker_start

    def https_start(base, body, timeout):
        real_start(base, body, timeout=timeout)
        return "https://broker.example.test/authorize?s=abc"

    monkeypatch.setattr(app_module, "broker_start", https_start)
    token = _csrf(client)
    before = client.get("/api/desktop/connect-status").get_json()
    data = client.post("/api/desktop/auth-url", json={}, headers={"X-CSRF-Token": token}).get_json()
    assert data == {"ok": True, "url": "https://broker.example.test/authorize?s=abc"}

    # Trình duyệt ngoài không có cookie phiên AdFlow vẫn hoàn tất được.
    from werkzeug.test import Client

    outside = Client(app)
    time.sleep(0.01)
    token_r, signature, nonce = behavior["sealed"]
    outside.get(f"/broker/finish?r={token_r}&sig={signature}&n={nonce}")
    after = client.get("/api/desktop/connect-status").get_json()
    assert after["state"] == "success"
    assert after["at"] > before["at"]
    assert after["account_count"] >= 1
    assert "access_token" not in json.dumps(after)


def test_broker_problem_navigates_with_message(app, client, monkeypatch):
    _ready(monkeypatch, client, app)
    monkeypatch.setattr(app_module, "broker_url", lambda: "")
    token = _csrf(client)
    data = client.post("/api/desktop/auth-url", json={}, headers={"X-CSRF-Token": token}).get_json()
    assert data["ok"] is False
    assert data["navigate"].startswith("/")



def test_file_lock_allows_only_one_instance_on_mac_and_linux(tmp_path):
    first = desktop.acquire_single_instance(tmp_path)
    assert first not in (None, True)
    try:
        import multiprocessing

        ctx = multiprocessing.get_context("spawn")
        with ctx.Pool(1) as pool:
            assert pool.apply(_try_lock_in_child, (str(tmp_path),)) is False
    finally:
        first.close()
    again = desktop.acquire_single_instance(tmp_path)
    assert again not in (None, True)
    again.close()


def _try_lock_in_child(path):
    import desktop as d
    from pathlib import Path as P

    got = d.acquire_single_instance(P(path))
    return got is not None


def test_mac_dialog_uses_osascript_with_escaped_text(monkeypatch):
    calls = []
    monkeypatch.setattr(desktop.sys, "platform", "darwin")
    monkeypatch.setattr(desktop, "_osascript", lambda script: calls.append(script) or "button returned:Có")
    assert desktop.message_box('Thoát "AdFlow"?\\ok', yes_no=True) is True
    assert 'display dialog "Thoát \\"AdFlow\\"?\\\\ok"' in calls[0]
    assert '{"Không", "Có"}' in calls[0]
    monkeypatch.setattr(desktop, "_osascript", lambda script: "button returned:Không")
    assert desktop.message_box("x", yes_no=True) is False


def test_frozen_mac_keeps_data_in_application_support(monkeypatch, tmp_path):
    import sys

    import appconfig

    monkeypatch.delenv("ADFLOW_DATA", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "AdFlow Pro.app" / "Contents" / "MacOS" / "AdFlowPro"))
    monkeypatch.setattr(appconfig.Path, "home", lambda: tmp_path)
    assert appconfig.resolve_data_dir() == tmp_path / "Library" / "Application Support" / "AdFlowPro" / "data"


def test_splash_html_loading_and_error_escape():
    loading = desktop.splash_html()
    assert "Đang khởi động" in loading and "__BODY__" not in loading
    err = desktop.splash_html("Cổng 8765 <bận>")
    assert "&lt;bận&gt;" in err and "Đang khởi động AdFlow" not in err


def test_run_with_splash_switches_to_app(monkeypatch, tmp_path):
    """Cửa sổ hiện ngay với màn chờ, nạp xong mới chuyển sang giao diện chính."""

    class FakeEvents:
        def __init__(self):
            self.closing = _Hook()

    class _Hook(list):
        def __iadd__(self, fn):
            self.append(fn)
            return self

    class FakeWindow:
        def __init__(self):
            self.events = FakeEvents()
            self.loaded = []

        def load_url(self, url):
            self.loaded.append(("url", url))

        def load_html(self, html):
            self.loaded.append(("html", html))

    win = FakeWindow()
    created = {}

    def fake_make(url=None, html=None):
        created.update(url=url, html=html)
        return win

    class FakeServer:
        stopped = False

        def stop(self):
            FakeServer.stopped = True

    class Cfg:
        public_base = "http://127.0.0.1:8765"

    class App:
        extensions = {"adflow": {"store": object()}}

    monkeypatch.setattr(desktop, "_make_window", fake_make)
    monkeypatch.setattr(desktop, "boot_backend", lambda argv, lp: (App(), Cfg(), FakeServer()))
    monkeypatch.setattr(desktop, "_start_webview", lambda data_dir, func=None: func())
    desktop.run_with_splash([], tmp_path, tmp_path / "x.log")
    assert created["url"] is None and "Đang khởi động" in created["html"]
    assert win.loaded == [("url", "http://127.0.0.1:8765/")]
    assert FakeServer.stopped
    assert win.events.closing[0]() in (True, False)


def test_run_with_splash_shows_boot_error(monkeypatch, tmp_path):
    loaded = []

    class W:
        class events:
            closing = []

        def load_html(self, html):
            loaded.append(html)

        def load_url(self, url):
            raise AssertionError("không được mở app khi lỗi")

    W.events.closing = type("H", (list,), {"__iadd__": lambda self, f: (self.append(f), self)[1]})()

    def boom(argv, lp):
        raise desktop.BootError("Cổng 8765 đang bị chương trình khác dùng.")

    monkeypatch.setattr(desktop, "_make_window", lambda url=None, html=None: W())
    monkeypatch.setattr(desktop, "boot_backend", boom)
    monkeypatch.setattr(desktop, "_start_webview", lambda data_dir, func=None: func())
    desktop.run_with_splash([], tmp_path, tmp_path / "x.log")
    assert loaded and "Cổng 8765" in loaded[0]
