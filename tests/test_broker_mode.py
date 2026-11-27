"""oauth_mode=broker. byo stays the default. Licenses here are signed by a key created in the test."""

import base64
import json
import logging
import socket
import sys
import threading
import time
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

import app as app_module
import appconfig
import mock_tiktok
from appconfig import DEFAULT_BROKER_URL, broker_url, normalize_broker_url
from broker_client import seal
from license import b64u_decode, check_license, issue_token

ROOT = Path(__file__).resolve().parents[1]
VECTOR = ROOT / "broker" / "test" / "vectors" / "seal-v1.json"
MARKER = "broker-token-MARKER-9f3a2c"


def test_release_build_pins_the_broker_url(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("ADFLOW_BROKER_URL", "https://evil-broker.evil.workers.dev")
    assert broker_url() == "https://adflow-broker.adflowpro.workers.dev"
    monkeypatch.setenv("ADFLOW_BROKER_URL", "https://adflow-broker.adflowpro.workers.dev")
    assert broker_url() == "https://adflow-broker.adflowpro.workers.dev"


def test_auth_error_shows_only_mapped_vietnamese_text(client):
    page = client.get("/auth_error?message=Goi%201900%20lay%20ma&code=please-call-now").get_data(as_text=True)
    assert "1900" not in page
    assert "please-call-now" not in page
    assert "thử lại" in page.lower()
    known = client.get("/auth_error?code=state").get_data(as_text=True)
    assert "thử lại" in known.lower()
    assert "state không hợp lệ" in known.lower() or "Mã đăng nhập" in known


def test_broker_public_key_file_enables_broker_and_absence_keeps_byo(app, client, monkeypatch, tmp_path):
    store = app.extensions["adflow"]["store"]
    missing = tmp_path / "missing.pem"
    monkeypatch.setattr(appconfig, "broker_public_key_path", lambda: missing)
    monkeypatch.delenv("ADFLOW_BROKER_PUBLIC_KEY", raising=False)
    store.set_setting("oauth_mode", "broker")
    byo = client.get("/settings").get_data(as_text=True)
    assert 'id="settings-app-id"' in byo
    assert "Nâng cao: dùng App riêng" not in byo
    present = tmp_path / "broker_public.pem"
    present.write_text(
        "-----BEGIN PUBLIC KEY-----\nMCowBQYDK2VwAyEAYK9b7d4t0v1n2m3p4q5r6s7t8u9v0w1x2y3z4A5B6C7=\n-----END PUBLIC KEY-----\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(appconfig, "broker_public_key_path", lambda: present)
    broker = client.get("/settings").get_data(as_text=True)
    assert "Đăng nhập qua AdFlow" in broker
    assert 'id="settings-advanced" open' not in broker


def test_sealed_manual_paste_is_not_accepted(app, client, monkeypatch):
    store, _iid, behavior, _signing = _ready(monkeypatch, client, app)
    before = store.read_token()
    client.get("/auth", follow_redirects=False)
    token_r, signature, nonce = behavior["sealed"]
    app.extensions["adflow"]["config"].support_manual_code = True
    pasted = client.post(
        "/manual-code",
        data={"csrf": _csrf(client), "redirect_text": f"{token_r}.{signature}.{nonce}"},
        follow_redirects=True,
    )
    text = pasted.get_data(as_text=True)
    assert pasted.status_code == 404
    assert store.read_token() == before
    assert MARKER not in text


def test_expired_broker_sessions_are_deleted_on_put(app):
    store = app.extensions["adflow"]["store"]
    store._write(
        "INSERT INTO broker_sessions (nonce, priv_enc, created_at, used) VALUES (?,?,?,0)",
        ("old-nonce", "stale", int(time.time()) - 1000),
    )
    store.put_broker_session("new-nonce", "fresh")
    assert store._one("SELECT nonce FROM broker_sessions WHERE nonce = ?", ("old-nonce",)) is None
    assert store._one("SELECT nonce FROM broker_sessions WHERE nonce = ?", ("new-nonce",))


def test_default_broker_url_is_the_public_worker_and_stays_overridable(monkeypatch):
    monkeypatch.delenv("ADFLOW_BROKER_URL", raising=False)
    assert broker_url() == DEFAULT_BROKER_URL == "https://adflow-broker.adflowpro.workers.dev"
    monkeypatch.setenv("ADFLOW_BROKER_URL", "http://127.0.0.1:8799")
    assert broker_url() == "http://127.0.0.1:8799"
    monkeypatch.setenv("ADFLOW_BROKER_URL", "https://evil.example/oauth")
    assert normalize_broker_url("https://evil.example/oauth") == ""
    assert broker_url() == ""
    monkeypatch.setenv("ADFLOW_BROKER_URL", "https://adflow-broker.adflowpro.workers.dev/oauth/callback")
    assert broker_url() == ""


def test_python_opens_the_fixed_seal_vector():
    data = json.loads(VECTOR.read_text(encoding="utf-8"))
    from cryptography.hazmat.primitives.serialization import load_der_private_key

    signing = load_der_private_key(base64.b64decode(data["broker_pkcs8_b64"]), password=None)
    exe = load_der_private_key(base64.b64decode(data["exe_pkcs8_b64"]), password=None)
    ephemeral = load_der_private_key(base64.b64decode(data["eph_pkcs8_b64"]), password=None)
    opened = __import__("broker_client").open_sealed(
        data["r"],
        data["sig"],
        data["n"],
        data["broker_public_pem"],
        base64.b64decode(data["exe_pkcs8_b64"]),
        data["payload"]["iid"],
    )
    assert opened["access_token"] == data["payload"]["access_token"]
    again = seal(
        data["payload"],
        b64u_decode(data["exe_pub_b64u"]),
        signing,
        iv=b64u_decode(data["iv_b64u"]),
        ephemeral=ephemeral,
    )
    assert again[0] == data["r"]
    assert again[1] == data["sig"]
    assert exe is not None


def _port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _license(store):
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode("ascii")
    iid = store.installation_id()
    token = issue_token(
        private,
        {"v": 1, "tier": "pro", "exp": 0, "installation_id": iid, "features": ["oauth", "accounts"], "customer": "broker-test"},
    )
    store.save_license(token)
    return public, iid


def _install_checker(monkeypatch, public_pem: str):
    from cryptography.hazmat.primitives.serialization import load_pem_public_key

    public = load_pem_public_key(public_pem.encode("ascii"))

    def wrapped(token, _public_key, **kwargs):
        return check_license(token, public, **kwargs)

    monkeypatch.setattr(app_module, "check_license", wrapped)


def _fake(port, signing, behavior):
    from flask import Flask, jsonify, request

    app = Flask("fake_broker")

    @app.get("/healthz")
    def health():
        return jsonify({"ok": True})

    @app.post("/oauth/start")
    def start():
        if behavior.get("hang"):
            time.sleep(behavior["hang"])
        body = request.get_json(force=True, silent=True) or {}
        behavior["starts"].append(body.get("installation_id"))
        iid = behavior.get("payload_iid") or body.get("installation_id")
        payload = {
            "access_token": MARKER,
            "advertiser_ids": ["7200000000000002001"],
            "scope": [1, 4],
            "nonce": body.get("nonce"),
            "iid": iid,
            "iat": 1700000000,
        }
        sealed = seal(
            payload,
            b64u_decode(body["exe_pub"]),
            signing,
            aad_iid=body.get("installation_id"),
        )
        behavior["sealed"] = sealed
        with mock_tiktok._lock:
            mock_tiktok.STATE["tokens"][MARKER] = "broker-test"
        return jsonify({"authorize_url": f"http://127.0.0.1:{port}/go"})

    @app.post("/token/revoke")
    def revoke():
        behavior["revokes"] += 1
        if behavior.get("revoke_fail"):
            return jsonify({"ok": False, "code": 500, "request_id": "rid-revoke"})
        return jsonify({"ok": True, "code": 0, "request_id": "rid-ok"})

    thread = threading.Thread(
        target=lambda: app.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False),
        daemon=True,
    )
    thread.start()
    return behavior


def _ready(monkeypatch, client, app, *, hang=0, payload_iid="", revoke_fail=False):
    store = app.extensions["adflow"]["store"]
    public, iid = _license(store)
    _install_checker(monkeypatch, public)
    signing = Ed25519PrivateKey.generate()
    pem = signing.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode("ascii")
    port = _port()
    behavior = {"starts": [], "sealed": None, "revokes": 0, "hang": hang, "payload_iid": payload_iid, "revoke_fail": revoke_fail}
    _fake(port, signing, behavior)
    monkeypatch.setenv("ADFLOW_BROKER_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setenv("ADFLOW_BROKER_PUBLIC_KEY", pem)
    store.set_setting("oauth_mode", "broker")
    deadline = time.time() + 3
    import urllib.request

    while time.time() < deadline:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=0.2)
            break
        except Exception:
            time.sleep(0.05)
    return store, iid, behavior, signing


def _csrf(client):
    client.get("/settings")
    with client.session_transaction() as sess:
        return sess["csrf"]


def test_byo_auth_does_not_call_a_broker(app, client, monkeypatch):
    behavior = {"starts": []}
    port = _port()

    def run():
        from flask import Flask, jsonify, request

        fake = Flask("unused")

        @fake.post("/oauth/start")
        def start():
            behavior["starts"].append(1)
            return jsonify({"authorize_url": "http://127.0.0.1/nope"})

        fake.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False)

    threading.Thread(target=run, daemon=True).start()
    monkeypatch.setenv("ADFLOW_BROKER_URL", f"http://127.0.0.1:{port}")
    started = client.get("/auth", follow_redirects=False)
    assert started.status_code == 302
    assert "/oauth/start" not in (started.headers.get("Location") or "")
    assert "mock-app" in (started.headers.get("Location") or "")
    assert behavior["starts"] == []


def test_broker_happy_path_saves_an_encrypted_token_and_syncs(app, client, monkeypatch, caplog):
    store, _iid, behavior, _signing = _ready(monkeypatch, client, app)
    with caplog.at_level(logging.DEBUG):
        started = client.get("/auth", follow_redirects=False)
    assert started.status_code == 302
    assert behavior["starts"] == [store.installation_id()]
    token_r, signature, nonce = behavior["sealed"]
    with caplog.at_level(logging.DEBUG):
        done = client.get(f"/broker/finish?r={token_r}&sig={signature}&n={nonce}", follow_redirects=True)
    page = done.get_data(as_text=True)
    assert store.read_token() == MARKER
    assert MARKER not in store.token_ciphertext()
    assert MARKER.encode() not in Path(store.db_path).read_bytes()
    assert MARKER not in page
    assert MARKER not in caplog.text
    assert store.list_accounts()
    assert any(row["action"] == "oauth" and row["detail"] == "broker" for row in store.recent_audit())
    cookie = client.get_cookie("session")
    assert cookie is None or MARKER not in (cookie.value or "")
    again = client.get(f"/broker/finish?r={token_r}&sig={signature}&n={nonce}", follow_redirects=True)
    assert "đã dùng" in again.get_data(as_text=True).lower() or "hết hạn" in again.get_data(as_text=True).lower()


def test_bad_signature_and_wrong_installation_are_rejected(app, client, monkeypatch):
    store, _iid, behavior, _signing = _ready(monkeypatch, client, app)
    before = store.read_token()
    client.get("/auth", follow_redirects=False)
    token_r, signature, nonce = behavior["sealed"]
    chars = list(signature)
    chars[8] = "A" if chars[8] != "A" else "B"
    bad = "".join(chars)
    denied = client.get(f"/broker/finish?r={token_r}&sig={bad}&n={nonce}", follow_redirects=True)
    denied_text = denied.get_data(as_text=True)
    assert "Thử lại" in denied_text
    assert "Dán mã" not in denied_text
    assert store.read_token() == before
    assert before != MARKER
    store2, _iid2, behavior2, _signing2 = _ready(monkeypatch, client, app, payload_iid="other-machine")
    before = store2.read_token()
    client.get("/auth", follow_redirects=False)
    token_r, signature, nonce = behavior2["sealed"]
    mismatched = client.get(f"/broker/finish?r={token_r}&sig={signature}&n={nonce}", follow_redirects=True)
    mismatched_text = mismatched.get_data(as_text=True)
    assert "Thử lại" in mismatched_text
    assert "Dán mã" not in mismatched_text
    assert store2.read_token() == before
    assert before != MARKER


def test_broker_timeout_flashes_and_revoke_failure_still_clears_the_local_token(app, client, monkeypatch):
    monkeypatch.setattr(app_module, "START_TIMEOUT", 0.3)
    _store, _iid, _behavior, _signing = _ready(monkeypatch, client, app, hang=1.2)
    timed = client.get("/auth", follow_redirects=True)
    assert timed.status_code == 200
    assert "Không kết nối được" in timed.get_data(as_text=True)
    store, _iid, behavior, _signing = _ready(monkeypatch, client, app, revoke_fail=True)
    client.get("/auth", follow_redirects=False)
    token_r, signature, nonce = behavior["sealed"]
    client.get(f"/broker/finish?r={token_r}&sig={signature}&n={nonce}", follow_redirects=True)
    assert store.read_token() == MARKER
    token = _csrf(client)
    cleared = client.post("/connections/1/delete", data={"csrf": token}, follow_redirects=True)
    assert store.read_token() == ""
    assert "Thu hồi" in cleared.get_data(as_text=True)
    assert behavior["revokes"] == 1


def test_settings_hides_app_credentials_in_broker_mode_and_confirms_the_switch(app, client, monkeypatch):
    page = client.get("/settings").get_data(as_text=True)
    assert 'id="settings-app-id"' in page
    store, _iid, _behavior, signing = _ready(monkeypatch, client, app)
    monkeypatch.delenv("ADFLOW_BROKER_URL", raising=False)
    shown = client.get("/settings").get_data(as_text=True)
    assert "Đăng nhập qua AdFlow" in shown
    assert "Nâng cao: dùng App TikTok riêng" in shown
    assert 'id="settings-advanced" open' not in shown
    csrf = _csrf(client)
    ask = client.post("/settings", data={"csrf": csrf, "action": "oauth_mode", "oauth_mode": "byo"})
    assert "Xác nhận đổi cách kết nối" in ask.get_data(as_text=True)
    assert store.get_setting("oauth_mode") == "broker"
    done = client.post(
        "/settings",
        data={"csrf": csrf, "action": "oauth_mode", "oauth_mode": "byo", "confirm": "1"},
        follow_redirects=True,
    )
    assert store.get_setting("oauth_mode") == "byo"
    assert "Đã đổi cách kết nối" in done.get_data(as_text=True)
    assert any(row["action"] == "oauth_mode" and row["detail"] == "byo" for row in store.recent_audit())
    assert signing.public_key()


def test_broker_finish_syncs_in_background_and_returns_at_once(app, client, monkeypatch):
    """Lỗi thật 28/11: /broker/finish mất 39,8s vì đồng bộ 115 TKQC ngay trong request."""
    import bulk  # noqa: F401  (nạp sẵn module, tránh lần đầu import làm chậm phép đo)

    store, _iid, behavior, _signing = _ready(monkeypatch, client, app)
    monkeypatch.setenv("ADFLOW_BG_SYNC", "1")
    store.replace_accounts([])
    client.get("/auth", follow_redirects=False)
    token_r, signature, nonce = behavior["sealed"]
    started = time.time()
    done = client.get(f"/broker/finish?r={token_r}&sig={signature}&n={nonce}", follow_redirects=True)
    page = done.get_data(as_text=True)
    assert done.status_code == 200
    assert "đồng bộ" in page and "chế độ nền" in page
    state = {}
    while time.time() - started < 20:
        state = client.get("/api/catalog-sync").get_json()
        if state["state"] != "running":
            break
        time.sleep(0.1)
    assert state["state"] == "done", state
    assert store.list_accounts()
    assert "catalog-sync" not in client.get("/accounts").get_data(as_text=True)


def test_broker_finish_in_external_browser_sends_the_user_back_to_the_app_window(app):
    from flask import render_template

    with app.test_request_context("/broker/finish"):
        from flask import g

        g.user = None
        g.license = app.extensions["adflow"]["license_state"]() if "license_state" in app.extensions["adflow"] else None
        html = render_template(
            "broker_finish.html",
            connect={"state": "success", "accounts": [], "account_count": 3, "syncing": True},
            onboarding_active=True,
            external_browser=True,
        )
    assert "Quay lại cửa sổ AdFlow Pro" in html
    assert "Tiếp tục thiết lập" not in html
    assert "af-onboarding.js" not in html
