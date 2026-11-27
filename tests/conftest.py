import contextvars
import os
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path

# Thread không kế thừa contextvars. Test mô phỏng request TikTok tới muộn gọi client
# từ thread riêng; seed của pytest phải đi theo, nếu không client từ chối ghi tiền.
_thread_start = threading.Thread.start


def _start_with_context(self):
    ctx = contextvars.copy_context()
    target, args, kwargs = self._target, self._args, self._kwargs

    def bound(*a, **k):
        if target is None:
            return None
        return ctx.run(target, *a, **k)

    self._target = bound
    self._args = args
    self._kwargs = kwargs
    return _thread_start(self)


threading.Thread.start = _start_with_context

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


@pytest.fixture(scope="session")
def mock_port():
    port = _free_port()
    os.environ["ADFLOW_MOCK_PORT"] = str(port)
    os.environ["ADFLOW_MODE"] = "mock"
    os.environ["ADFLOW_API_BASE"] = f"http://127.0.0.1:{port}/open_api/v1.3"
    os.environ["ADFLOW_AUTH_BASE"] = f"http://127.0.0.1:{port}"
    from mock_tiktok import create_mock_app

    app = create_mock_app()

    def _run():
        app.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False)

    import threading

    threading.Thread(target=_run, daemon=True).start()
    deadline = time.time() + 5
    while time.time() < deadline:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=0.3)
            return port
        except Exception:
            time.sleep(0.05)
    raise RuntimeError("mock không lên")


@pytest.fixture()
def app(mock_port, tmp_path):
    os.environ["ADFLOW_MODE"] = "mock"
    os.environ["ADFLOW_DATA"] = str(tmp_path)
    os.environ["ADFLOW_DB"] = str(tmp_path / "adflow.db")
    os.environ["ADFLOW_API_BASE"] = f"http://127.0.0.1:{mock_port}/open_api/v1.3"
    os.environ["ADFLOW_AUTH_BASE"] = f"http://127.0.0.1:{mock_port}"
    os.environ["ADFLOW_OPEN_MOCK"] = "1"
    os.environ["ADFLOW_SUPPORT"] = "0"
    os.environ["ADFLOW_APP_ID"] = "mock-app"
    os.environ["ADFLOW_APP_SECRET"] = "mock-secret"
    os.environ.pop("ADFLOW_TOKEN_KEY", None)
    from appconfig import load_config
    import app as app_module
    import mock_tiktok

    mock_tiktok.reset()
    application = app_module.create_app(load_config(), start_scheduler=False)
    app_module.seed_mock_connection(application)
    application.config["TESTING"] = True
    return application


@pytest.fixture()
def client(app):
    return app.test_client()


_SEED_OFF = {
    "tests.test_moneymap_gate",
    "tests.test_money_gateway",
    "tests.test_gate_review",
    "tests.test_tiktok_u_audit",
}


@pytest.fixture(autouse=True)
def _open_money_seed_for_legacy_tests(request):
    """Test cũ gieo dữ liệu bằng TikTokAPI nên được mở seed. Test cổng (moneymap,
    gateway, K-audit, review) chạy với seed đóng để client từ chối ghi tiền."""
    import money_gateway

    if request.module.__name__ in _SEED_OFF:
        token = money_gateway.suspend_seed()
        yield
        money_gateway.resume_seed(token)
        return
    token = money_gateway.open_test_seed()
    yield
    money_gateway.close_test_seed(token)


@pytest.fixture(autouse=True)
def _reset_tiktok_endpoint_pauses():
    from tiktok_api import clear_endpoint_pauses

    clear_endpoint_pauses()
    yield
    clear_endpoint_pauses()
