"""QA R45: mock chỉ khởi động khi chế độ hiệu lực là mock."""

import socket
import urllib.request

from flask import Flask

import app as app_module
from appconfig import load_config
from tests.test_qa_r18 import _csrf
from tests.test_sandbox import _as_admin


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _quiet(monkeypatch, tmp_path):
    app_module._mock_started = False
    app_module._scheduler_started = False
    monkeypatch.setattr(app_module, "_start_scheduler", lambda app: None)
    monkeypatch.delenv("ADFLOW_MODE", raising=False)
    monkeypatch.delenv("ADFLOW_API_BASE", raising=False)
    monkeypatch.delenv("ADFLOW_AUTH_BASE", raising=False)
    monkeypatch.setenv("ADFLOW_DATA", str(tmp_path))
    monkeypatch.setenv("ADFLOW_DB", str(tmp_path / "adflow.db"))
    monkeypatch.setenv("ADFLOW_OPEN_MOCK", "0")
    monkeypatch.setenv("ADFLOW_ADMIN_PASSWORD", "LivePass@123")
    monkeypatch.setenv("ADFLOW_HOST", "127.0.0.1")


def _save_mode(mode: str) -> None:
    first = app_module.create_app(load_config(), start_scheduler=False)
    first.extensions["adflow"]["store"].set_setting("preferred_mode", mode)
    app_module._mock_started = False


def _hold(port: int) -> socket.socket:
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    sock.listen(1)
    return sock


def _stub_product_run(monkeypatch, seen: dict) -> None:
    original = Flask.run

    def fake_run(self, *args, **kwargs):
        if "adflow" in getattr(self, "extensions", {}):
            seen["mode"] = self.extensions["adflow"]["config"].mode
            return None
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Flask, "run", fake_run)


def test_saved_live_or_sandbox_does_not_start_mock_or_touch_its_port(monkeypatch, tmp_path):
    hits: list[str] = []
    real_open = urllib.request.urlopen

    def spy(url, *args, **kwargs):
        hits.append(str(getattr(url, "full_url", url)))
        return real_open(url, *args, **kwargs)

    monkeypatch.setattr(urllib.request, "urlopen", spy)
    seen: dict = {}
    _stub_product_run(monkeypatch, seen)
    for saved in ("live", "sandbox"):
        hits.clear()
        data = tmp_path / saved
        data.mkdir()
        _quiet(monkeypatch, data)
        _save_mode(saved)
        port = _free_port()
        monkeypatch.setenv("ADFLOW_MOCK_PORT", str(port))
        busy = _hold(port)
        try:
            app_module.main([])
        finally:
            busy.close()
        assert seen["mode"] == saved
        assert not any(f":{port}" in item for item in hits)


def test_busy_mock_port_does_not_crash_a_non_mock_start(monkeypatch, tmp_path):
    _quiet(monkeypatch, tmp_path)
    _save_mode("live")
    port = _free_port()
    monkeypatch.setenv("ADFLOW_MOCK_PORT", str(port))
    seen: dict = {}
    _stub_product_run(monkeypatch, seen)
    busy = _hold(port)
    try:
        app_module.main([])
    finally:
        busy.close()
    assert seen["mode"] == "live"


def test_mock_flag_forces_mock_even_when_live_is_saved(monkeypatch, tmp_path):
    _quiet(monkeypatch, tmp_path)
    _save_mode("live")
    port = _free_port()
    monkeypatch.setenv("ADFLOW_MOCK_PORT", str(port))
    seen: dict = {}
    _stub_product_run(monkeypatch, seen)
    app_module._mock_started = False
    app_module.main(["--mock"])
    assert seen["mode"] == "mock"
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=2) as response:
        assert response.status == 200


def test_switching_to_mock_in_settings_starts_the_server(monkeypatch, tmp_path):
    _quiet(monkeypatch, tmp_path)
    _save_mode("sandbox")
    port = _free_port()
    monkeypatch.setenv("ADFLOW_MOCK_PORT", str(port))
    app_module._mock_started = False
    application = app_module.create_app(load_config(), start_scheduler=False)
    assert application.extensions["adflow"]["config"].mode == "sandbox"
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=0.3)
        raise AssertionError("mock đã lắng nghe trước khi chuyển chế độ")
    except OSError:
        pass
    client = application.test_client()
    _as_admin(client, application.extensions["adflow"]["store"])
    token = _csrf(client, "/settings")
    page = client.post("/mode", data={"csrf": token, "app_mode": "mock"}, follow_redirects=True)
    assert page.status_code == 200
    assert application.extensions["adflow"]["config"].mode == "mock"
    assert "Đã chuyển chế độ" in page.get_data(as_text=True)
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=2) as response:
        assert response.status == 200
