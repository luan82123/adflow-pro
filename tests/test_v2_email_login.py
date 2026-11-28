"""V2: khách đăng ký / đăng nhập bằng email ngay trong app; người bán cấp gói cho email; không nhập key."""

from __future__ import annotations

import json
import socket
import threading
import time
import urllib.request

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import app as app_module
from license import b64u_decode, check_license, issue_token


def _port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture()
def server(monkeypatch):
    """Máy chủ tài khoản V2 giả: lưu tài khoản trong bộ nhớ, người bán cấp gói bằng cách sửa state."""
    from flask import Flask, jsonify, request

    signing = Ed25519PrivateKey.generate()
    public = signing.public_key()
    state = {"accounts": {}, "devices": {}, "calls": []}
    fake = Flask("fake-v2")

    def body_for(acc, iid, refresh=None):
        status = "disabled" if acc.get("disabled") else ("active" if acc.get("tier") else "no_plan")
        if acc.get("tier") and acc.get("exp") and acc["exp"] < time.time():
            status = "expired"
        out = {"ok": True, "status": status, "email": acc["email"], "tier": acc.get("tier") or "", "plan_exp": acc.get("exp") or 0,
               "contact": "Zalo 0775434989"}
        if refresh:
            out["refresh"] = refresh
        if status == "active":
            out["license"] = issue_token(signing, {"v": 1, "tier": acc["tier"], "exp": int(time.time()) + 7 * 86400, "installation_id": iid,
                                                   "features": [], "customer": acc["email"], "max_ad_accounts": 0, "note": "acct:1"})
        return out

    @fake.get("/healthz")
    def health():
        return jsonify({"ok": True})

    @fake.post("/v2/app/register")
    def register():
        b = request.get_json()
        state["calls"].append(("register", b))
        email = b["email"].strip().lower()
        if email in state["accounts"]:
            return jsonify({"ok": False, "error": "email_taken"}), 409
        if len(b["password"]) < 8 or b["password"] != b["again"]:
            return jsonify({"ok": False, "error": "password_weak", "message": "Mật khẩu cần ít nhất 8 ký tự."}), 400
        state["accounts"][email] = {"email": email, "password": b["password"], "tier": "", "exp": 0}
        refresh = f"ref-{email}-" + "x" * 30
        state["devices"][refresh] = email
        return jsonify(body_for(state["accounts"][email], b["installation_id"], refresh))

    @fake.post("/v2/app/login")
    def login():
        b = request.get_json()
        state["calls"].append(("login", b))
        acc = state["accounts"].get(b["email"])
        if not acc or acc["password"] != b["password"]:
            return jsonify({"ok": False, "error": "bad_credentials"}), 401
        refresh = f"ref-{acc['email']}-" + "y" * 30
        state["devices"][refresh] = acc["email"]
        return jsonify(body_for(acc, b["installation_id"], refresh))

    @fake.post("/v2/app/refresh")
    def refresh():
        b = request.get_json()
        state["calls"].append(("refresh", b))
        email = state["devices"].get(b["refresh"])
        if not email:
            return jsonify({"ok": False, "error": "device_removed"}), 401
        return jsonify(body_for(state["accounts"][email], b["installation_id"]))

    port = _port()
    threading.Thread(target=lambda: fake.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False), daemon=True).start()
    deadline = time.time() + 5
    while time.time() < deadline:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=0.3)
            break
        except Exception:
            time.sleep(0.05)
    monkeypatch.setenv("ADFLOW_ACCOUNT_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setattr(app_module, "check_license", lambda token, _pk, **kw: check_license(token, public, **kw))
    return state


@pytest.fixture()
def v2app(mock_port, tmp_path, monkeypatch, server):
    monkeypatch.setenv("ADFLOW_MODE", "mock")
    monkeypatch.setenv("ADFLOW_DATA", str(tmp_path))
    monkeypatch.setenv("ADFLOW_DB", str(tmp_path / "adflow.db"))
    monkeypatch.setenv("ADFLOW_API_BASE", f"http://127.0.0.1:{mock_port}/open_api/v1.3")
    monkeypatch.setenv("ADFLOW_AUTH_BASE", f"http://127.0.0.1:{mock_port}")
    monkeypatch.setenv("ADFLOW_OPEN_MOCK", "0")
    monkeypatch.setenv("ADFLOW_SUPPORT", "0")
    monkeypatch.setenv("ADFLOW_EMAIL_LOGIN", "1")
    monkeypatch.delenv("ADFLOW_TOKEN_KEY", raising=False)
    from appconfig import load_config

    application = app_module.create_app(load_config(), start_scheduler=False)
    application.config["TESTING"] = True
    return application


def _csrf(client):
    client.get("/login")
    with client.session_transaction() as sess:
        return sess["csrf"]


def _register(client, email="khach@example.com", password="MatKhau#2026"):
    return client.post("/login", data={"csrf": _csrf(client), "action": "register", "email": email, "name": "Khách", "phone": "0900",
                                       "password": password, "again": password})


def test_fresh_install_has_no_local_admin_password_and_shows_email_login(v2app):
    store = v2app.extensions["adflow"]["store"]
    assert store.user_count() == 0 and store.get_setting("must_set_admin_password") != "1"
    client = v2app.test_client()
    first = client.get("/accounts")
    assert first.status_code == 302 and "/login" in first.headers["Location"]
    page = client.get("/login").get_data(as_text=True)
    assert "Đăng ký" in page and "không cần nhập key" in page and "Mã 2FA" not in page
    reg = client.get("/login?tab=register").get_data(as_text=True)
    assert 'name="again"' in reg and 'name="phone"' in reg


def test_register_in_app_waits_for_seller_then_opens_without_key(v2app, server):
    store = v2app.extensions["adflow"]["store"]
    client = v2app.test_client()
    resp = _register(client)
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/cho-kich-hoat")
    sent = server["calls"][0][1]
    assert sent["installation_id"] == store.installation_id() and sent["device_label"]
    pending = client.get("/cho-kich-hoat").get_data(as_text=True)
    assert "Đang chờ kích hoạt gói" in pending and "khach@example.com" in pending and "Zalo 0775434989" in pending
    # Chưa có gói: mọi trang khác đều về màn hình chờ.
    for path in ("/accounts", "/templates", "/settings", "/license"):
        r = client.get(path)
        assert r.status_code == 302 and r.headers["Location"].endswith("/cho-kich-hoat"), path
    assert not store.read_license_token() or "khach" not in store.read_license_token()
    # Người bán cấp gói Agency cho email → kiểm tra lại là vào được, license gắn máy này.
    server["accounts"]["khach@example.com"]["tier"] = "agency"
    with client.session_transaction() as sess:
        token = sess["csrf"]
    check = client.post("/cho-kich-hoat/kiem-tra", headers={"X-CSRF-Token": token}).get_json()
    assert check["status"] == "active"
    payload = json.loads(b64u_decode(store.read_license_token().split(".")[1]))
    assert payload["tier"] == "agency" and payload["installation_id"] == store.installation_id()
    assert client.get("/accounts").status_code == 200
    lic = client.get("/license").get_data(as_text=True)
    assert "Không cần nhập key" in lic and 'name="license_key"' not in lic


def test_login_wrong_password_and_duplicate_email_messages(v2app, server):
    client = v2app.test_client()
    _register(client)
    client.post("/logout", data={"csrf": _csrf(client)})
    dup = _register(client)
    assert dup.status_code == 400 and "đã có tài khoản" in dup.get_data(as_text=True)
    weak = _register(client, "khac@example.com", "123")
    assert "ít nhất 8 ký tự" in weak.get_data(as_text=True)
    wrong = client.post("/login", data={"csrf": _csrf(client), "action": "login", "email": "khach@example.com", "password": "sai"})
    assert wrong.status_code == 400 and "không đúng" in wrong.get_data(as_text=True)


def test_machine_remembers_login_until_logout(v2app, server):
    server["accounts"]["chu@example.com"] = {"email": "chu@example.com", "password": "MatKhau#2026", "tier": "pro", "exp": 0}
    client = v2app.test_client()
    ok = client.post("/login", data={"csrf": _csrf(client), "action": "login", "email": "chu@example.com", "password": "MatKhau#2026"})
    assert ok.status_code == 302 and ok.headers["Location"].endswith("/accounts")
    # Đóng app mở lại (phiên mới, cookie mất) → tự vào.
    fresh = v2app.test_client()
    assert fresh.get("/accounts").status_code == 200
    fresh.post("/logout", data={"csrf": _csrf(fresh)})
    store = v2app.extensions["adflow"]["store"]
    assert not store.get_secret_setting("account_refresh") and not store.get_setting("account_email")
    again = v2app.test_client().get("/accounts")
    assert again.status_code == 302 and "/login" in again.headers["Location"]


def test_expired_plan_and_removed_device(v2app, server):
    server["accounts"]["chu@example.com"] = {"email": "chu@example.com", "password": "MatKhau#2026", "tier": "pro", "exp": 0}
    client = v2app.test_client()
    client.post("/login", data={"csrf": _csrf(client), "action": "login", "email": "chu@example.com", "password": "MatKhau#2026"})
    server["accounts"]["chu@example.com"]["exp"] = int(time.time()) - 5
    with v2app.test_request_context():
        v2app.extensions["adflow"]["account_refresh_once"](force=True)
    r = client.get("/accounts")
    assert r.headers["Location"].endswith("/cho-kich-hoat")
    assert "Gói đã hết hạn" in client.get("/cho-kich-hoat").get_data(as_text=True)
    server["devices"].clear()
    with v2app.test_request_context():
        msg = v2app.extensions["adflow"]["account_refresh_once"](force=True)
    assert "gỡ" in msg
    gone = v2app.test_client().get("/accounts")
    assert "/login" in gone.headers["Location"]
