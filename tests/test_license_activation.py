"""Kích hoạt key bán sẵn ADFLOW-XXXX-XXXX-XXXX qua máy chủ (broker /license/activate)."""

from __future__ import annotations

import socket
import threading
import time
import urllib.request

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

import app as app_module
from broker_client import BrokerError, broker_activate, is_short_key, normalize_short_key
from license import check_license, issue_token

KEY = "ADFLOW-GN68-YKW5-TCL5"


def _port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _server(signing, behavior):
    from flask import Flask, jsonify, request

    port = _port()
    fake = Flask("fake-activate")

    @fake.get("/healthz")
    def health():
        return jsonify({"ok": True})

    @fake.post("/license/activate")
    def activate():
        body = request.get_json()
        behavior["calls"].append(body)
        behavior["ua"] = request.headers.get("User-Agent", "")
        if behavior.get("error"):
            status = {"key_used": 409, "key_unknown": 404}.get(behavior["error"], 400)
            return jsonify({"ok": False, "error": behavior["error"]}), status
        token = issue_token(
            signing,
            {"v": 1, "tier": "pro", "exp": int(time.time()) + 30 * 86400, "installation_id": body["installation_id"],
             "features": [], "customer": "Khach A", "max_ad_accounts": 0, "note": f"key:{body['key']}"},
        )
        return jsonify({"ok": True, "license": token, "tier": "pro"})

    threading.Thread(target=lambda: fake.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False), daemon=True).start()
    deadline = time.time() + 5
    while time.time() < deadline:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=0.3)
            break
        except Exception:
            time.sleep(0.05)
    return f"http://127.0.0.1:{port}"


@pytest.fixture()
def fake(monkeypatch):
    signing = Ed25519PrivateKey.generate()
    public = signing.public_key()
    behavior = {"calls": []}
    base = _server(signing, behavior)
    monkeypatch.setenv("ADFLOW_BROKER_URL", base)

    def wrapped(token, _public_key, **kwargs):
        return check_license(token, public, **kwargs)

    monkeypatch.setattr(app_module, "check_license", wrapped)
    return base, behavior


def _csrf(client):
    client.get("/settings")
    with client.session_transaction() as sess:
        return sess["csrf"]


def test_short_key_shape():
    assert is_short_key(KEY)
    assert is_short_key(" adflow-gn68-ykw5-tcl5 ")
    assert is_short_key("ADFLOW–GN68–YKW5–TCL5")  # gạch dài khi dán từ Zalo/Word
    assert normalize_short_key("adflow-gn68 -ykw5-tcl5") == KEY
    assert not is_short_key("adflow1.abc.def")
    assert not is_short_key("ADFLOW-GN68-YKW5")
    assert not is_short_key("ADFLOW-GN68-YKW5-TCL0")  # 0 không có trong bảng ký tự


def test_short_key_activates_and_saves_license_for_this_machine(app, client, fake):
    base, behavior = fake
    store = app.extensions["adflow"]["store"]
    resp = client.post("/license", data={"csrf": _csrf(client), "license_key": "adflow-gn68-ykw5-tcl5", "email": " Khach@Gmail.com "}, follow_redirects=True)
    page = resp.get_data(as_text=True)
    assert behavior["calls"] == [{"key": KEY, "installation_id": store.installation_id(), "email": "khach@gmail.com"}]
    assert "Đã kích hoạt gói pro" in page
    # Cloudflare chặn UA "Python-urllib" trước khi tới Worker: app phải tự xưng AdFlowPro.
    assert behavior["ua"].startswith("AdFlowPro/")
    saved = store.read_license_token()
    assert saved.startswith("adflow1.")
    import json
    from license import b64u_decode

    payload = json.loads(b64u_decode(saved.split(".")[1]))
    assert payload["installation_id"] == store.installation_id()
    assert payload["note"] == f"key:{KEY}"


def test_short_key_used_on_another_machine_shows_clear_error(app, client, fake):
    _base, behavior = fake
    behavior["error"] = "key_used"
    store = app.extensions["adflow"]["store"]
    before = store.read_license_token()
    resp = client.post(
        "/license", data={"csrf": _csrf(client), "license_key": KEY, "email": "a@b.vn", "next": "onboarding"}, follow_redirects=True
    )
    assert "đã kích hoạt trên máy khác" in resp.get_data(as_text=True)
    assert store.read_license_token() == before


def test_activation_server_down_is_reported(monkeypatch):
    port = _port()  # không có gì lắng nghe
    with pytest.raises(BrokerError) as err:
        broker_activate(f"http://127.0.0.1:{port}", KEY, "a" * 32, timeout=1)
    assert "Không kết nối được" in str(err.value)


def test_unknown_key_message(fake):
    base, behavior = fake
    behavior["error"] = "key_unknown"
    with pytest.raises(BrokerError) as err:
        broker_activate(base, KEY, "a" * 32)
    assert "không tồn tại" in str(err.value)


def test_short_key_needs_email_before_calling_the_server(app, client, fake):
    _base, behavior = fake
    resp = client.post("/license", data={"csrf": _csrf(client), "license_key": KEY, "email": "sai"}, follow_redirects=True)
    assert "Nhập email của bạn" in resp.get_data(as_text=True)
    assert behavior["calls"] == []


def test_pages_show_the_email_field(app, client):
    assert 'name="email"' in client.get("/license").get_data(as_text=True)
