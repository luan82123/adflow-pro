"""R30: token sandbox không được gọi production, host sandbox bị ghim, audit bật lại có ID."""

import app as app_module
from appconfig import LIVE_API, SANDBOX_API, ConfigError, load_config
from license import LicenseResult
from tests.test_qa_r18 import _csrf, _spec
from tests.test_qa_r25 import A, _api, _bodies, _launch, _names
from tiktok_api import TikTokAPI, TikTokError


def _allow_license(monkeypatch):
    monkeypatch.setattr(
        app_module,
        "check_license",
        lambda *args, **kwargs: LicenseResult(valid=True, tier="ai", features={"accounts", "oauth", "bulk", "wizard"}),
    )


def test_switching_to_live_does_not_send_the_sandbox_token(app, client, monkeypatch):
    _allow_license(monkeypatch)
    store = app.extensions["adflow"]["store"]
    config = app.extensions["adflow"]["config"]
    store.clear_token()
    store.save_token("sandbox-secret", ["111"], "sandbox")
    calls: list[tuple[str, str]] = []

    def record(self, *args, **kwargs):
        calls.append((self.api_base, self.access_token))
        raise TikTokError("không được gọi")

    monkeypatch.setattr(TikTokAPI, "bc_get", record)
    monkeypatch.setattr(TikTokAPI, "advertiser_info", record)
    client.post("/mode", data={"csrf": _csrf(client), "app_mode": "live"})
    assert config.mode == "live"
    assert config.api_base == LIVE_API
    page = client.post("/sync", data={"csrf": _csrf(client)}, follow_redirects=True)
    assert calls == []
    assert "Không gửi request" in page.get_data(as_text=True)
    assert store.read_token("sandbox") == "sandbox-secret"
    assert store.read_token("live") == ""


def test_relaunch_live_does_not_read_the_sandbox_token(tmp_path, monkeypatch):
    _allow_license(monkeypatch)
    monkeypatch.setenv("ADFLOW_ADMIN_PASSWORD", "LivePass@123")
    monkeypatch.setenv("ADFLOW_MODE", "sandbox")
    monkeypatch.setenv("ADFLOW_DATA", str(tmp_path))
    monkeypatch.setenv("ADFLOW_DB", str(tmp_path / "adflow.db"))
    monkeypatch.setenv("ADFLOW_OPEN_MOCK", "0")
    monkeypatch.delenv("ADFLOW_API_BASE", raising=False)
    monkeypatch.delenv("ADFLOW_AUTH_BASE", raising=False)
    monkeypatch.setenv("ADFLOW_API_BASE", SANDBOX_API)
    monkeypatch.setenv("ADFLOW_AUTH_BASE", "https://sandbox-ads.tiktok.com/portal/auth")
    monkeypatch.setenv("ADFLOW_SANDBOX_ACCESS_TOKEN", "sandbox-secret")
    monkeypatch.setenv("ADFLOW_SANDBOX_ADVERTISER_IDS", "111")
    first = app_module.create_app(load_config(), start_scheduler=False)
    assert first.extensions["adflow"]["store"].read_token("sandbox") == "sandbox-secret"
    monkeypatch.delenv("ADFLOW_API_BASE", raising=False)
    monkeypatch.delenv("ADFLOW_AUTH_BASE", raising=False)
    monkeypatch.setenv("ADFLOW_MODE", "live")
    monkeypatch.delenv("ADFLOW_SANDBOX_ACCESS_TOKEN", raising=False)
    second = app_module.create_app(load_config(), start_scheduler=False)
    store = second.extensions["adflow"]["store"]
    config = second.extensions["adflow"]["config"]
    assert config.mode == "live"
    assert config.api_base == LIVE_API
    assert store.read_token("live") == ""
    assert store.read_token("sandbox") == "sandbox-secret"
    calls: list[str] = []

    def record(self, *args, **kwargs):
        calls.append(self.access_token)
        raise TikTokError("không được gọi")

    monkeypatch.setattr(TikTokAPI, "bc_get", record)
    monkeypatch.setattr(TikTokAPI, "advertiser_info", record)
    http = second.test_client()
    http.get("/login")
    admin = store.list_users()[0]
    with http.session_transaction() as sess:
        sess["user_id"] = admin["id"]
        sess["auth_epoch"] = int(admin.get("session_epoch") or 0)
        csrf = sess["csrf"]
    page = http.post("/sync", data={"csrf": csrf}, follow_redirects=True)
    assert calls == []
    assert "Không gửi request" in page.get_data(as_text=True)


def test_switching_to_sandbox_does_not_send_the_live_token(app, client, monkeypatch):
    _allow_license(monkeypatch)
    store = app.extensions["adflow"]["store"]
    config = app.extensions["adflow"]["config"]
    store.save_token("live-secret", ["222"], ["ads"])
    calls: list[str] = []

    def record(self, *args, **kwargs):
        calls.append(self.access_token)
        raise TikTokError("không được gọi")

    monkeypatch.setattr(TikTokAPI, "advertiser_info", record)
    monkeypatch.setattr(TikTokAPI, "bc_get", record)
    client.post("/mode", data={"csrf": _csrf(client), "app_mode": "sandbox"})
    assert config.mode == "sandbox"
    assert "sandbox-ads.tiktok.com" in config.api_base
    page = client.post("/sync", data={"csrf": _csrf(client)}, follow_redirects=True)
    assert calls == []
    assert "Không gửi request" in page.get_data(as_text=True)
    assert store.read_token("live") == "live-secret"
    page = client.get("/settings")
    assert "Token Sandbox và token Live được lưu riêng" in page.get_data(as_text=True)


def test_sandbox_api_base_cannot_point_at_production(monkeypatch, tmp_path):
    monkeypatch.setenv("ADFLOW_MODE", "sandbox")
    monkeypatch.setenv("ADFLOW_DATA", str(tmp_path))
    monkeypatch.setenv("ADFLOW_DB", str(tmp_path / "adflow.db"))
    monkeypatch.setenv("ADFLOW_API_BASE", LIVE_API)
    try:
        load_config()
        raise AssertionError("phải từ chối")
    except ConfigError as exc:
        assert "sandbox-ads.tiktok.com" in str(exc)
    monkeypatch.setenv("ADFLOW_API_BASE", SANDBOX_API)
    monkeypatch.setenv("ADFLOW_AUTH_BASE", "https://sandbox-ads.tiktok.com/portal/auth")
    config = load_config()
    assert config.api_base == SANDBOX_API.rstrip("/")


def test_reenable_tick_audits_the_enabled_ids(app, client):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    api.campaign_status_update(A, [camp["campaign_id"]], "DISABLE")
    store.update_job_status(job["id"], "cancelled")
    store.set_setting(f"job_cancel:{job['id']}", "1")
    store._write("UPDATE job_items SET result_json = '{}' WHERE job_id = ?", (job["id"],))
    store._write("UPDATE launch_claims SET campaign_id = '', adgroup_id = '', ad_id = '' WHERE version_id = ?", ("r25",))
    store.schedule_late_reconcile(
        "r25", A, job["id"], 0, "manual", _bodies(camp, group, ad, "ENABLE"), {}, False, 60,
    )
    store._write(
        "UPDATE late_reconcile SET phase = 'tail', next_at = '2099-01-01 00:00:00' WHERE version_id = ?",
        ("r25",),
    )
    client.post(f"/jobs/{job['id']}/reenable", data={"csrf": _csrf(client)}, follow_redirects=True)
    assert _names(api)[0]["operation_status"] == "ENABLE"
    details = " ".join(row.get("detail") or "" for row in store.recent_audit(30) if row["action"] in ("reenable", "late_enable"))
    assert camp["campaign_id"] in details
    assert group["adgroup_id"] in details
    assert ad["ad_id"] in details
