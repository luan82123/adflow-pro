"""Tài khoản AdFlow online: app đăng nhập bằng email + mật khẩu thay key, tự làm mới license."""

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
def broker(monkeypatch):
    from flask import Flask, jsonify, request

    signing = Ed25519PrivateKey.generate()
    public = signing.public_key()
    state = {"logins": [], "refreshes": [], "tier": "pro", "error": "", "refresh_error": ""}
    fake = Flask("fake-accounts")

    def license_for(iid: str, tier: str) -> str:
        return issue_token(
            signing,
            {"v": 1, "tier": tier, "exp": int(time.time()) + 7 * 86400, "installation_id": iid, "features": [],
             "customer": "khach@example.com", "max_ad_accounts": 0, "note": "acct:1"},
        )

    @fake.get("/healthz")
    def health():
        return jsonify({"ok": True})

    @fake.post("/account/app-login")
    def login():
        body = request.get_json()
        state["logins"].append(body)
        if state["error"]:
            return jsonify({"ok": False, "error": state["error"], "contact": "Zalo 0900"}), 403
        if body["password"] != "MatKhau#2026":
            return jsonify({"ok": False, "error": "bad_credentials"}), 401
        return jsonify({"ok": True, "license": license_for(body["installation_id"], state["tier"]), "tier": state["tier"],
                        "plan_exp": int(time.time()) + 30 * 86400, "email": body["email"], "refresh": "r" * 43})

    @fake.post("/account/app-refresh")
    def refresh():
        body = request.get_json()
        state["refreshes"].append(body)
        if state["refresh_error"]:
            return jsonify({"ok": False, "error": state["refresh_error"]}), 403
        return jsonify({"ok": True, "license": license_for(body["installation_id"], state["tier"]), "tier": state["tier"],
                        "plan_exp": int(time.time()) + 60 * 86400, "email": "khach@example.com"})

    port = _port()
    threading.Thread(target=lambda: fake.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False), daemon=True).start()
    deadline = time.time() + 5
    while time.time() < deadline:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=0.3)
            break
        except Exception:
            time.sleep(0.05)
    monkeypatch.setenv("ADFLOW_BROKER_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setattr(app_module, "check_license", lambda token, _pk, **kw: check_license(token, public, **kw))
    return state


def _csrf(client):
    client.get("/settings")
    with client.session_transaction() as sess:
        return sess["csrf"]


def test_license_page_offers_account_login_and_signup_link(client, broker):
    page = client.get("/license").get_data(as_text=True)
    assert 'name="account_email"' in page and 'name="account_password"' in page
    assert "/dang-ky" in page
    assert "Có key bán sẵn" in page


def test_login_saves_license_bound_to_this_machine_and_refresh_token_encrypted(app, client, broker):
    store = app.extensions["adflow"]["store"]
    resp = client.post(
        "/license",
        data={"csrf": _csrf(client), "account_email": " Khach@Example.com ", "account_password": "MatKhau#2026"},
        follow_redirects=True,
    )
    page = resp.get_data(as_text=True)
    assert "Đã đăng nhập tài khoản khach@example.com" in page
    sent = broker["logins"][0]
    assert sent["email"] == "khach@example.com" and sent["installation_id"] == store.installation_id()
    assert sent["device_label"]
    payload = json.loads(b64u_decode(store.read_license_token().split(".")[1]))
    assert payload["installation_id"] == store.installation_id()
    assert store.get_secret_setting("account_refresh") == "r" * 43
    assert "r" * 43 not in (store.get_setting("account_refresh") or "")
    assert "Tài khoản khach@example.com" in client.get("/license").get_data(as_text=True)


def test_wrong_password_and_no_plan_show_clear_messages(app, client, broker):
    store = app.extensions["adflow"]["store"]
    before = store.read_license_token()
    wrong = client.post("/license", data={"csrf": _csrf(client), "account_email": "khach@example.com", "account_password": "sai"}, follow_redirects=True)
    assert "mật khẩu tài khoản AdFlow không đúng" in wrong.get_data(as_text=True)
    broker["error"] = "no_plan"
    no_plan = client.post(
        "/license", data={"csrf": _csrf(client), "account_email": "khach@example.com", "account_password": "MatKhau#2026"}, follow_redirects=True
    )
    text = no_plan.get_data(as_text=True)
    assert "chưa có gói" in text and "Zalo 0900" in text and "Liên hệ người bán (Liên hệ" not in text
    assert store.read_license_token() == before


def test_refresh_picks_up_new_plan_and_records_removed_device(app, client, broker):
    store = app.extensions["adflow"]["store"]
    client.post("/license", data={"csrf": _csrf(client), "account_email": "khach@example.com", "account_password": "MatKhau#2026"})
    broker["tier"] = "agency"
    resp = client.post("/license/account-refresh", data={"csrf": _csrf(client)}, follow_redirects=True)
    assert "Đã cập nhật gói" in resp.get_data(as_text=True)
    assert json.loads(b64u_decode(store.read_license_token().split(".")[1]))["tier"] == "agency"
    assert broker["refreshes"][-1] == {"installation_id": store.installation_id(), "refresh": "r" * 43}

    # Không đến hạn thì vòng nền không gọi mạng.
    calls = len(broker["refreshes"])
    with app.test_request_context():
        assert app.extensions["adflow"]["account_refresh_once"]() == ""
    assert len(broker["refreshes"]) == calls

    broker["refresh_error"] = "device_removed"
    with app.test_request_context():
        problem = app.extensions["adflow"]["account_refresh_once"](force=True)
    assert "đã bị gỡ" in problem
    assert "đã bị gỡ" in client.get("/license").get_data(as_text=True)


def test_account_logout_forgets_refresh_token(app, client, broker):
    store = app.extensions["adflow"]["store"]
    client.post("/license", data={"csrf": _csrf(client), "account_email": "khach@example.com", "account_password": "MatKhau#2026"})
    client.post("/license/account-logout", data={"csrf": _csrf(client)})
    assert not store.get_secret_setting("account_refresh")
    assert not store.get_setting("account_email")
    assert 'name="account_email"' in client.get("/license").get_data(as_text=True)


def test_onboarding_license_step_shows_account_login(client, broker):
    page = client.get("/welcome?step=license").get_data(as_text=True)
    assert 'name="account_email"' in page
    assert 'name="next" value="onboarding"' in page
