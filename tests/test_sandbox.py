"""Sandbox: token dán tay, URL đăng nhập không bị nối đôi, và BC không gọi API."""

import app as app_module
from appconfig import LIVE_AUTH, SANDBOX_AUTH
from license import LicenseResult
from security import hash_password
from tests.test_qa_r18 import _csrf
from tiktok_api import TikTokAPI, TikTokError


def test_auth_url_does_not_append_portal_auth_twice():
    api = TikTokAPI("https://sandbox-ads.tiktok.com/open_api/v1.3")
    sandbox = api.auth_url(SANDBOX_AUTH, "app", "http://127.0.0.1:8765/callback", "state")
    live = api.auth_url(LIVE_AUTH, "app", "http://127.0.0.1:8765/callback", "state")
    mock = api.auth_url("http://127.0.0.1:9", "app", "http://127.0.0.1:8765/callback", "state")
    assert sandbox.startswith("https://sandbox-ads.tiktok.com/portal/auth?")
    assert "/portal/auth/portal/auth" not in sandbox
    assert live.startswith("https://business-api.tiktok.com/portal/auth?")
    assert "/portal/auth/portal/auth" not in live
    assert mock.startswith("http://127.0.0.1:9/portal/auth?")


def _as_admin(client, store):
    admin = store.get_user("admin@adflow.local")
    with client.session_transaction() as sess:
        sess["user_id"] = admin["id"]
        sess["auth_epoch"] = int(admin.get("session_epoch") or 0)
        sess["logged_in"] = True
        sess["csrf"] = "sandbox-csrf"


def test_sandbox_token_is_stored_encrypted_and_not_logged(app, client):
    config = app.extensions["adflow"]["config"]
    config.mode = "sandbox"
    store = app.extensions["adflow"]["store"]
    _as_admin(client, store)
    secret = "sbx-token-khong-duoc-lo"
    token = "sandbox-csrf"
    page = client.post(
        "/sandbox/token",
        data={"csrf": token, "access_token": secret, "advertiser_ids": "7200000000000002001, 7200000000000002002"},
        follow_redirects=True,
    )
    assert page.status_code == 200
    assert secret not in page.get_data(as_text=True)
    assert store.read_token("sandbox") == secret
    assert store.read_token("live") != secret
    assert secret not in store.token_ciphertext("sandbox")
    assert store.token_meta("sandbox")["advertiser_ids"] == ["7200000000000002001", "7200000000000002002"]
    assert all(secret not in (row.get("detail") or "") for row in store.recent_audit(20))
    assert "đã lưu token sandbox" in " ".join(row.get("detail") or "" for row in store.recent_audit(20))


def test_sandbox_token_requires_admin_and_csrf(app, client):
    config = app.extensions["adflow"]["config"]
    config.mode = "sandbox"
    store = app.extensions["adflow"]["store"]
    store.upsert_user("staff-sbx@x.vn", hash_password("Staff@123"), "staff")
    client.post("/login", data={"csrf": _csrf(client, "/login"), "email": "staff-sbx@x.vn", "password": "Staff@123"})
    denied = client.post(
        "/sandbox/token",
        data={"csrf": _csrf(client), "access_token": "nope", "advertiser_ids": "1"},
    )
    assert denied.status_code == 403
    client.post("/logout", data={"csrf": _csrf(client)})
    missing = client.post("/sandbox/token", data={"access_token": "nope", "advertiser_ids": "1"})
    assert missing.status_code == 400


def test_sandbox_env_token_is_applied_without_logging(tmp_path, monkeypatch):
    monkeypatch.setenv("ADFLOW_MODE", "sandbox")
    monkeypatch.setenv("ADFLOW_DATA", str(tmp_path))
    monkeypatch.setenv("ADFLOW_DB", str(tmp_path / "adflow.db"))
    monkeypatch.setenv("ADFLOW_OPEN_MOCK", "0")
    monkeypatch.setenv("ADFLOW_API_BASE", "https://sandbox-ads.tiktok.com/open_api/v1.3")
    monkeypatch.setenv("ADFLOW_AUTH_BASE", "https://sandbox-ads.tiktok.com/portal/auth")
    monkeypatch.setenv("ADFLOW_SANDBOX_ACCESS_TOKEN", "env-sandbox-token")
    monkeypatch.setenv("ADFLOW_SANDBOX_ADVERTISER_IDS", "111, 222")
    from appconfig import load_config
    import app as app_module

    application = app_module.create_app(load_config(), start_scheduler=False)
    store = application.extensions["adflow"]["store"]
    assert store.read_token("sandbox") == "env-sandbox-token"
    assert store.read_token("live") == ""
    assert "env-sandbox-token" not in store.token_ciphertext("sandbox")
    assert store.token_meta("sandbox")["advertiser_ids"] == ["111", "222"]


def test_sandbox_skips_business_center_pixel_link_and_invite(app, client, monkeypatch):
    config = app.extensions["adflow"]["config"]
    config.mode = "sandbox"
    monkeypatch.setattr(
        app_module,
        "check_license",
        lambda *args, **kwargs: LicenseResult(valid=True, tier="ai", features={"asset_share", "accounts", "oauth"}),
    )
    _as_admin(client, app.extensions["adflow"]["store"])

    def boom(self, *args, **kwargs):
        raise AssertionError("không được gọi API Business Center")

    monkeypatch.setattr(TikTokAPI, "bc_get", boom)
    monkeypatch.setattr(TikTokAPI, "bc_member_invite", boom)
    monkeypatch.setattr(TikTokAPI, "bc_pixel_link_update", boom)
    monkeypatch.setattr(TikTokAPI, "bc_asset_assign", boom)
    token = "sandbox-csrf"
    users = client.get("/assets/users")
    assert "không hỗ trợ trên Sandbox" in users.get_data(as_text=True)
    pixels = client.get("/assets/pixels")
    assert "không hỗ trợ trên Sandbox" in pixels.get_data(as_text=True)
    invited = client.post(
        "/assets/users/invite",
        data={"csrf": token, "bc_id": "1", "emails": "a@b.c", "user_role": "STANDARD"},
        follow_redirects=True,
    )
    assert "không hỗ trợ trên Sandbox" in invited.get_data(as_text=True)
    linked = client.post(
        "/assets/pixels/link",
        data={"csrf": _csrf(client), "bc_id": "1", "pixel_id": "9", "advertiser_ids": "1"},
        follow_redirects=True,
    )
    assert "không hỗ trợ trên Sandbox" in linked.get_data(as_text=True)
    refreshed = client.post("/connections/refresh-all", data={"csrf": _csrf(client)}, follow_redirects=True)
    assert refreshed.status_code == 200


def test_dedupe_script_refuses_a_non_sandbox_host(monkeypatch):
    import scripts.sandbox_dedupe_check as check

    monkeypatch.setenv("ADFLOW_API_BASE", "https://business-api.tiktok.com/open_api/v1.3")
    monkeypatch.setenv("ADFLOW_SANDBOX_ACCESS_TOKEN", "secret")
    monkeypatch.setenv("ADFLOW_SANDBOX_ADVERTISER_IDS", "1")
    try:
        check.main()
        raise AssertionError("phải từ chối")
    except SystemExit as exc:
        assert exc.code == 2
