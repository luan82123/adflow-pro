"""RC: hợp nhất giấy phép, onboarding, trợ giúp, broker key, và bản bán."""

import hashlib
import sqlite3
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat

import app as app_module
import appconfig
import license_tool
from appconfig import load_config
from broker_client import signature_ok
from license import TIER_FEATURES, b64u_encode, check_license, dev_public_key, features_for_tier, issue_token
from version import APP_VERSION

ROOT = Path(__file__).resolve().parents[1]
BROKER_SHA = "e00d9204b17c5f6d15d678a617450ffbe52a17ec62c9b8366046a00a5528cdf9"
MARKER = "tok-rc-PLAINTEXT-9f3c"


def _private():
    return Ed25519PrivateKey.generate()


def _token(private, **payload):
    body = {
        "v": 1,
        "tier": "pro",
        "customer": "rc",
        "features": ["oauth"],
        "exp": 0,
        "installation_id": "",
    }
    body.update(payload)
    return issue_token(private, body)


def test_old_pro_and_basic_pick_up_new_tier_keys():
    private = _private()
    public = private.public_key()
    old_pro = ["oauth", "accounts", "bulk", "wizard", "templates", "unlimited_accounts"]
    pro = check_license(_token(private, tier="pro", features=old_pro, max_ad_accounts=0), public)
    assert pro.allows("bulk_edit") and pro.allows("guard") and pro.allows("log")
    assert pro.allows("alerts") is False
    assert pro.max_ad_accounts == 0
    basic = check_license(
        _token(private, tier="basic", features=["oauth", "accounts", "bulk", "wizard"], max_ad_accounts=5),
        public,
    )
    assert basic.allows("guard") and basic.allows("log")
    assert basic.allows("bulk_edit") is False and basic.allows("alerts") is False
    assert basic.max_ad_accounts == 5


def test_union_keeps_custom_features_and_fills_empty_lists():
    private = _private()
    public = private.public_key()
    agency = check_license(_token(private, tier="agency", features=["oauth", "custom_flag"]), public)
    assert agency.allows("alerts") and agency.allows("custom_flag") and agency.allows("guard")
    empty = check_license(_token(private, tier="pro", features=[]), public)
    assert empty.features == set(TIER_FEATURES["pro"])
    missing = check_license(issue_token(private, {"v": 1, "tier": "ai", "exp": 0}), public)
    assert missing.allows("monitor") and missing.allows("bulk_edit") and missing.allows("log")


def test_invalid_license_messages_stay_exact():
    private = _private()
    public = private.public_key()
    assert check_license("", public).reason == "Chưa có giấy phép."
    assert check_license("nope", public).reason == "Định dạng giấy phép không đúng."
    assert check_license("adflow1.aaaa.bbbb", public).reason == "Chữ ký giấy phép không hợp lệ."
    expired = check_license(_token(private, exp=1), public, now=10)
    assert expired.valid is False and expired.reason == "Giấy phép đã hết hạn."
    assert expired.allows("oauth") is False
    mismatch = check_license(_token(private, installation_id="machine-a"), public, installation_id="machine-b")
    assert mismatch.reason == "Giấy phép không khớp máy cài đặt này."
    demo = check_license(_token(private), public, require_installation_id=True)
    assert demo.reason == "License demo chỉ dùng ở chế độ mock."


def test_frozen_build_rejects_an_unbound_license_and_dev_path_does_not(monkeypatch):
    private = _private()
    public = private.public_key()
    token = _token(private, installation_id="")
    monkeypatch.setattr(app_module, "release_build", lambda: True)
    sold = app_module._verify_license(token, public, mode="live", installation_id="box", require_installation_id=True)
    assert sold.valid is False
    assert sold.reason == "Giấy phép bán phải gắn với máy cài đặt này."
    monkeypatch.setattr(app_module, "release_build", lambda: False)
    dev = app_module._verify_license(token, public, mode="live", installation_id="box", require_installation_id=True)
    assert dev.reason == "License demo chỉ dùng ở chế độ mock."
    mock = check_license(token, public, sold_binding=False, require_installation_id=False)
    assert mock.valid is True


def test_prod_issue_requires_installation_id_and_features_are_a_supplement(tmp_path, monkeypatch, capsys):
    private = _private()
    key_path = tmp_path / "private.pem"
    key_path.write_bytes(private.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    pub_path = tmp_path / "public.pem"
    pub_path.write_bytes(private.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))
    monkeypatch.setattr("license.embedded_public_key", lambda: private.public_key())
    refused = license_tool.main(
        ["issue", "--private", str(key_path), "--tier", "pro", "--customer", "Khach", "--days", "30"]
    )
    assert refused == 2
    assert "installation-id" in capsys.readouterr().err
    out = tmp_path / "license.adflow"
    issued = license_tool.main(
        [
            "issue",
            "--private",
            str(key_path),
            "--tier",
            "pro",
            "--customer",
            "Khach",
            "--days",
            "30",
            "--installation-id",
            "may-1",
            "--features",
            "custom_flag",
            "--out",
            str(out),
        ]
    )
    assert issued == 0
    inspected = license_tool.main(["inspect", "--public", str(pub_path), "--license", str(out), "--installation-id", "may-1"])
    printed = capsys.readouterr().out
    assert inspected == 0
    for key in features_for_tier("pro"):
        assert key in printed
    assert "custom_flag" in printed


def test_bundled_broker_key_matches_and_a_different_key_is_rejected(monkeypatch):
    path = ROOT / "keys" / "broker_public.pem"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == BROKER_SHA
    monkeypatch.delenv("ADFLOW_BROKER_PUBLIC_KEY", raising=False)
    loaded = appconfig.broker_public_key_pem()
    assert loaded == path.read_text(encoding="utf-8").strip()
    assert appconfig.BROKER_PUBLIC_KEY_PEM == loaded
    other = _private()
    signature = b64u_encode(other.sign(b"payload.nonce"))
    assert signature_ok("payload", signature, "nonce", loaded) is False


def test_sold_spec_omits_demo_licenses_and_the_dev_key():
    sold = (ROOT / "AdFlow.sold.spec").read_text(encoding="utf-8")
    assert '("keys/prod_public.pem", "keys")' in sold
    assert '("keys/broker_public.pem", "keys")' in sold
    assert "demo-ai.adflow" not in sold
    assert "demo-basic.adflow" not in sold
    assert '("keys/dev_public.pem"' not in sold
    assert "license_tool" in sold
    assert "private.pem" not in sold.lower()
    dev = (ROOT / "AdFlow.spec").read_text(encoding="utf-8")
    assert '("keys/dev_public.pem", "keys")' in dev
    assert '("keys/broker_public.pem", "keys")' in dev


def test_empty_support_contact_hides_the_line(app, monkeypatch):
    monkeypatch.setattr("appconfig.SUPPORT_CONTACT", "")
    page = app.test_client().get("/about").get_data(as_text=True)
    help_page = app.test_client().get("/help").get_data(as_text=True)
    assert 'id="about-support"' not in page
    assert "Liên hệ người bán:" not in page
    assert 'id="help-support"' not in help_page


def test_help_and_about_render_without_leaking_a_planted_token(client, app):
    store = app.extensions["adflow"]["store"]
    store.set_setting("planted_note", MARKER)
    store.audit("note", MARKER, "admin@adflow.local", "127.0.0.1")
    help_page = client.get("/help")
    body = help_page.get_data(as_text=True)
    assert help_page.status_code == 200
    assert "Run anyway" in body
    assert r"%LOCALAPPDATA%\AdFlowPro\data" in body
    assert "TikTok đang giới hạn tốc độ của app, thử lại sau 5 phút" in body
    assert MARKER not in body
    about = client.get("/about")
    about_body = about.get_data(as_text=True)
    assert about.status_code == 200
    assert APP_VERSION in about_body
    assert MARKER not in about_body
    assert "Zalo 0775434989" in body
    assert "Zalo 0775434989" in about_body
    assert "Liên hệ người bán:" in about_body
    login = client.get("/login")
    assert login.status_code == 200
    assert "/welcome" not in (login.headers.get("Location") or "")


def test_existing_install_is_not_sent_through_onboarding(client):
    accounts = client.get("/accounts")
    assert accounts.status_code == 200
    assert "/welcome" not in (accounts.headers.get("Location") or "")
    login = client.get("/login")
    assert login.status_code == 200


def test_basic_bulk_edit_is_still_locked(client, app):
    store = app.extensions["adflow"]["store"]
    demo = (ROOT / "keys" / "demo-basic.adflow").read_text(encoding="utf-8")
    checked = check_license(demo, dev_public_key())
    assert checked.allows("guard") and checked.allows("log")
    assert checked.allows("bulk_edit") is False
    store.save_license(demo)
    page = client.get("/campaigns", follow_redirects=True)
    assert "Gói hiện tại không có tính năng này. Mở trang Giấy phép để nâng cấp." in page.get_data(as_text=True)


def test_manual_code_is_404_in_broker_mode_and_rejects_a_sealed_paste(client, app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    store.set_setting("oauth_mode", "broker")
    missing = client.post("/manual-code", data={"csrf": "x", "redirect_text": "r=1&sig=2"})
    assert missing.status_code in (400, 404)
    if missing.status_code != 404:
        page = client.get("/manual-code")
        assert page.status_code == 404
    else:
        assert client.get("/manual-code").status_code == 404
    store.set_setting("oauth_mode", "byo")
    app.extensions["adflow"]["config"].support_manual_code = True
    monkeypatch.delenv("ADFLOW_BROKER_PUBLIC_KEY", raising=False)
    before = store.read_token()
    with client.session_transaction() as sess:
        sess["oauth_state"] = "state-rc"
        token = sess["csrf"]
    pasted = client.post(
        "/manual-code",
        data={"csrf": token, "state": "state-rc", "redirect_text": "https://x/?r=abc&sig=def", "auth_code": "", "code_kind": "broker"},
    )
    assert pasted.status_code == 400
    assert "Không nhận mã" in pasted.get_data(as_text=True)
    assert store.read_token() == before
    assert "adflowb1." not in pasted.get_data(as_text=True) or "Không nhận mã" in pasted.get_data(as_text=True)


def test_first_run_without_a_password_goes_to_welcome_and_never_writes_the_password(tmp_path, monkeypatch):
    monkeypatch.setenv("ADFLOW_MODE", "live")
    monkeypatch.setenv("ADFLOW_DATA", str(tmp_path))
    monkeypatch.setenv("ADFLOW_DB", str(tmp_path / "adflow.db"))
    monkeypatch.setenv("ADFLOW_OPEN_MOCK", "0")
    monkeypatch.setenv("ADFLOW_HOST", "127.0.0.1")
    monkeypatch.delenv("ADFLOW_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("ADFLOW_API_BASE", raising=False)
    monkeypatch.delenv("ADFLOW_AUTH_BASE", raising=False)
    application = app_module.create_app(load_config(), start_scheduler=False)
    store = application.extensions["adflow"]["store"]
    assert store.get_setting("must_set_admin_password") == "1"
    assert not (tmp_path / "initial_admin_password").exists()
    client = application.test_client()
    login = client.get("/login")
    assert login.status_code == 302
    assert "/welcome" in login.headers["Location"]
    assert "Adflow@123" not in login.get_data(as_text=True)
    with client.session_transaction() as sess:
        csrf = sess.get("csrf") or ""
        if not csrf:
            pass
    page = client.get("/welcome")
    assert page.status_code == 302 or page.status_code == 200
    welcome = client.get("/welcome?step=admin")
    text = welcome.get_data(as_text=True)
    assert welcome.status_code == 200
    assert "Adflow@123" not in text
    with client.session_transaction() as sess:
        csrf = sess["csrf"]
    weak = client.post(
        "/welcome/admin",
        data={"csrf": csrf, "admin_email": "owner@shop.vn", "new_password": "abcdefghij", "new_password_confirm": "abcdefghij"},
    )
    assert store.get_setting("must_set_admin_password") == "1"
    same = client.post(
        "/welcome/admin",
        data={"csrf": csrf, "admin_email": "Owner@shop.vn", "new_password": "owner@shop.vn", "new_password_confirm": "owner@shop.vn"},
    )
    assert same.status_code == 302
    assert store.get_setting("must_set_admin_password") == "1"
    note = tmp_path / "initial_admin_password"
    note.write_text("khong-duoc-hien\n", encoding="utf-8")
    done = client.post(
        "/welcome/admin",
        data={"csrf": csrf, "admin_email": "owner@shop.vn", "new_password": "ShopPass1234", "new_password_confirm": "ShopPass1234"},
    )
    assert done.status_code == 302
    assert "license" in done.headers["Location"]
    assert store.get_setting("must_set_admin_password") == "0"
    assert not note.exists()
    assert "ShopPass1234" not in done.get_data(as_text=True)
    assert "khong-duoc-hien" not in done.get_data(as_text=True)


def test_live_login_hides_the_mock_password(tmp_path, monkeypatch):
    monkeypatch.setenv("ADFLOW_MODE", "live")
    monkeypatch.setenv("ADFLOW_DATA", str(tmp_path))
    monkeypatch.setenv("ADFLOW_DB", str(tmp_path / "adflow.db"))
    monkeypatch.setenv("ADFLOW_OPEN_MOCK", "0")
    monkeypatch.setenv("ADFLOW_HOST", "127.0.0.1")
    monkeypatch.setenv("ADFLOW_ADMIN_PASSWORD", "LivePass@123")
    monkeypatch.delenv("ADFLOW_API_BASE", raising=False)
    monkeypatch.delenv("ADFLOW_AUTH_BASE", raising=False)
    application = app_module.create_app(load_config(), start_scheduler=False)
    page = application.test_client().get("/login")
    assert page.status_code == 200
    assert "Adflow@123" not in page.get_data(as_text=True)


def test_license_page_uses_none_for_open_ended_expiry_and_blocks_open_redirects(client, app):
    from rcflow import vn_expiry

    assert vn_expiry(0) == (None, None)
    store = app.extensions["adflow"]["store"]
    private = _private()
    token = issue_token(private, {"v": 1, "tier": "pro", "features": [], "exp": 0, "installation_id": store.installation_id(), "customer": "rc"})
    # Chữ ký không phải khoá nhúng: trang vẫn render giấy phép demo sẵn có.
    page = client.get("/license")
    assert page.status_code == 200
    assert "ADFLOW-XXXX" not in page.get_data(as_text=True)
    with client.session_transaction() as sess:
        csrf = sess["csrf"]
    bounced = client.post("/license/activate", data={"csrf": csrf, "license_key": "nope", "next": "https://evil.example/phish"})
    assert bounced.status_code == 302
    assert "evil.example" not in bounced.headers["Location"]
    assert "/license" in bounced.headers["Location"]
    assert "welcome" not in bounced.headers["Location"]
    back = client.post("/license/activate", data={"csrf": csrf, "license_key": token, "next": "onboarding"})
    assert back.status_code == 302
    assert "/welcome" in back.headers["Location"]
    assert "step=license" in back.headers["Location"]


def test_old_database_keeps_its_rows_and_skips_onboarding(tmp_path, monkeypatch):
    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT UNIQUE, password_hash TEXT, role TEXT, totp_secret TEXT, created_at TEXT)")
    conn.execute("INSERT INTO settings (key, value) VALUES ('legacy_marker', 'kept-8efcbd8')")
    conn.execute(
        "INSERT INTO users (email, password_hash, role, created_at) VALUES ('admin@adflow.local', 'hash', 'admin', '2026-01-01')"
    )
    conn.commit()
    conn.close()
    from security import load_or_create_token_key
    from storage import Storage

    key = load_or_create_token_key(tmp_path / "token.key", "")
    first = Storage(db, key)
    assert first.get_setting("legacy_marker") == "kept-8efcbd8"
    assert first.user_count() == 1
    assert first.get_setting("must_set_admin_password", "") == ""
    second = Storage(db, key)
    assert second.get_setting("legacy_marker") == "kept-8efcbd8"
    assert second._one("SELECT name FROM sqlite_master WHERE name = 'broker_sessions'")
    monkeypatch.setenv("ADFLOW_MODE", "mock")
    monkeypatch.setenv("ADFLOW_DATA", str(tmp_path))
    monkeypatch.setenv("ADFLOW_DB", str(db))
    monkeypatch.setenv("ADFLOW_OPEN_MOCK", "1")
    application = app_module.create_app(load_config(), start_scheduler=False)
    response = application.test_client().get("/accounts")
    assert response.status_code == 200
    assert application.extensions["adflow"]["store"].get_setting("legacy_marker") == "kept-8efcbd8"


def test_allow_live_write_off_blocks_and_on_requires_confirm(client, app, monkeypatch):
    from appconfig import bind_runtime_config

    store = app.extensions["adflow"]["store"]
    store.set_setting("allow_live_write", "0")
    bind_runtime_config(None)
    monkeypatch.setenv("ADFLOW_MODE", "live")
    from guard import live_bulk_locked, live_write_enabled

    assert live_write_enabled(store) is False
    assert live_bulk_locked(store) is True
    monkeypatch.delenv("ADFLOW_MODE", raising=False)
    bind_runtime_config(app.extensions["adflow"]["config"])
    client.get("/settings")
    with client.session_transaction() as sess:
        csrf = sess["csrf"]
    refused = client.post("/settings", data={"csrf": csrf, "action": "live_write", "allow_live_write": "1"})
    assert store.get_setting("allow_live_write") == "0"
    assert refused.status_code == 302
    client.post("/settings", data={"csrf": csrf, "action": "live_write", "allow_live_write": "1", "confirm": "1"})
    assert store.get_setting("allow_live_write") == "1"
