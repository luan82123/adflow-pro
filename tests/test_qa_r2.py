"""Hồi quy QA R2."""

import io
from pathlib import Path

import builder
from appconfig import load_config
from license import embedded_public_key
from security import hash_password

ROOT = Path(__file__).resolve().parents[1]


def _csrf(client, path="/accounts"):
    client.get(path)
    with client.session_transaction() as sess:
        return sess["csrf"]


def test_mock_ignores_external_api_base(monkeypatch, tmp_path):
    monkeypatch.setenv("ADFLOW_MODE", "mock")
    monkeypatch.setenv("ADFLOW_MOCK_PORT", "8091")
    monkeypatch.setenv("ADFLOW_API_BASE", "https://business-api.tiktok.com/open_api/v1.3")
    monkeypatch.setenv("ADFLOW_AUTH_BASE", "https://business-api.tiktok.com")
    monkeypatch.setenv("ADFLOW_DATA", str(tmp_path))
    config = load_config()
    assert config.api_base == "http://127.0.0.1:8091/open_api/v1.3"
    assert config.auth_base == "http://127.0.0.1:8091"
    assert "ADFLOW_ALLOW_DEV_LICENSE_KEY" not in (ROOT / "app.py").read_text(encoding="utf-8")


def test_empty_run_real_does_not_create_and_bulk_defaults_to_dry_run(client, app):
    store = app.extensions["adflow"]["store"]
    accounts = [row["advertiser_id"] for row in store.list_accounts()[:3]]
    token = _csrf(client)
    spec = builder.empty_spec()
    spec["campaign"]["campaign_name"] = "Ngam"
    spec["campaign"]["objective_type"] = "TRAFFIC"
    spec["adgroup"]["adgroup_name"] = "Nhom"
    spec["ad"]["ad_texts"] = ["x"]
    spec["ad"]["display_name"] = "AdFlow"
    spec["ad"]["identity_type"] = "CUSTOMIZED_USER"
    spec["ad"]["video_id"] = "v"
    spec["ad"]["landing_page_url"] = "https://example.com"
    spec["campaign"]["budget"] = 300000
    spec["adgroup"]["budget"] = 300000
    store.save_wizard_draft("ngam", spec, "Ngam", "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["selected"] = accounts
        sess["wizard_draft_id"] = "ngam"
        sess["csrf"] = token
    before = len(store.list_jobs())
    empty = client.post("/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    assert empty.status_code == 302
    assert len(store.list_jobs()) == before
    implied = client.post("/bulk", data={"csrf": token, "enabled": accounts[0], "job_name": "ngam"}, follow_redirects=False)
    assert implied.status_code == 302
    job_id = int(implied.headers["Location"].rstrip("/").split("/")[-1])
    assert store.get_job(job_id)["dry_run"] is True


def test_save_minimums_keeps_app_id_and_settings_render(client, app):
    store = app.extensions["adflow"]["store"]
    store.set_setting("app_id", "mock-app")
    token = _csrf(client)
    saved = client.post(
        "/settings",
        data={"csrf": token, "min_campaign_daily_VND": "999999", "min_campaign_daily_USD": "50", "min_campaign_daily_GBP": "50", "min_adgroup_daily_VND": "200000", "min_adgroup_daily_USD": "20", "min_adgroup_daily_GBP": "20"},
        follow_redirects=False,
    )
    assert saved.status_code == 302
    assert store.get_setting("app_id") == "mock-app"
    page = client.get("/settings")
    assert page.status_code == 200
    assert "999999" in page.get_data(as_text=True)
    assert 'name="app_id"' in page.get_data(as_text=True)
    assert 'name="app_secret"' in page.get_data(as_text=True)
    assert 'name="app_mode"' in page.get_data(as_text=True)


def test_staff_cannot_invite_admin_or_disable_emergency(client, app):
    store = app.extensions["adflow"]["store"]
    store.upsert_user("staff2@x.vn", hash_password("Staff@123"), "staff")
    token = _csrf(client, "/login")
    client.post("/login", data={"csrf": token, "email": "staff2@x.vn", "password": "Staff@123"})
    with client.session_transaction() as sess:
        token = sess["csrf"]
    invite = client.post("/assets/users/invite", data={"csrf": token, "bc_id": "7100000000000001001", "emails": "attacker@evil.com", "user_role": "ADMIN"})
    assert invite.status_code == 403
    assign = client.post("/assets/users/assign", data={"csrf": token, "bc_id": "7100000000000001001", "advertiser_id": "7200000000000002001", "advertiser_role": "ADMIN", "user_id": "1"})
    assert assign.status_code == 403
    stop = client.post("/ai", data={"csrf": token, "action": "emergency", "enabled": "0"})
    assert stop.status_code == 403
    deleted = client.post("/connections/1/delete", data={"csrf": token, "guard_confirm": "1"})
    assert deleted.status_code == 403
    assert store.token_meta()["connected"] is True


def test_budget_action_uses_real_adgroup_and_percent(monkeypatch):
    import app as app_module

    class Api:
        def __init__(self):
            self.budget = None
            self.paused = None

        def adgroup_get(self, advertiser_id):
            return {"list": [{"adgroup_id": "AG1", "budget": 1000000, "budget_mode": "BUDGET_MODE_TOTAL"}]}

        last_request_id = ""

        def adgroup_budgets_update(self, advertiser_id, budget_mode, rows):
            self.budget = (rows[0]["adgroup_id"], rows[0]["budget"])

        def campaign_get(self, advertiser_id):
            return {"list": [{"campaign_id": "C9"}]}

        def campaign_status_update(self, advertiser_id, ids, status):
            self.paused = (ids, status)

    class Store:
        def get_setting(self, key, default=""):
            return default

        def list_accounts(self):
            return [{"advertiser_id": "1", "currency": "VND"}]

        def log_change(self, **kwargs):
            return None

    api = Api()
    app_module._execute(api, "1", {"action": "decrease_budget"}, 10, store=Store())
    assert api.budget == ("AG1", 900000.0)
    app_module._execute(api, "1", {"action": "pause_campaign"}, 0)
    assert api.paused == (["C9"], "DISABLE")


def test_template_name_is_not_inlined_into_javascript(client, app):
    store = app.extensions["adflow"]["store"]
    store.save_template("'+alert(1)+'", {"objective": "TRAFFIC"})
    html = client.get("/templates").get_data(as_text=True)
    assert "onsubmit=\"return confirm('Xoá mẫu" not in html
    assert "data-confirm-name" in html
    assert "Giám sát" in client.get("/accounts").get_data(as_text=True)


def test_gmv_payload_includes_account_bc_and_future_start():
    template = builder.form_to_template({"objective": "GMV_MAX", "store_id": "store-1", "roas_bid": "2.5", "campaign_name": "Shop", "budget_VND": "500000"})
    spec = builder.template_to_spec(template)
    body = builder.payloads("7200000000000002001", spec, bc_id="7100000000000001001")
    assert body["campaign"]["store_authorized_bc_id"] == "7100000000000001001"
    assert not body["campaign"]["schedule_start_time"].startswith("2026-01-01")


def test_run_real_refuses_an_already_real_job(client, app):
    store = app.extensions["adflow"]["store"]
    job_id = store.create_job("that", builder.empty_spec(), [{"advertiser_id": "7200000000000002001"}], dry_run=False)
    token = _csrf(client)
    before = len(store.list_jobs())
    response = client.post(f"/jobs/{job_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert response.status_code == 200
    assert len(store.list_jobs()) == before


def test_rule_threshold_abc_does_not_500(client):
    token = _csrf(client)
    response = client.post("/ai", data={"csrf": token, "action": "rule", "threshold": "abc", "action_percent": "abc", "name": "x"})
    assert response.status_code == 302


def test_disabling_totp_requires_a_secret_and_pending_is_not_in_the_cookie(client, app):
    store = app.extensions["adflow"]["store"]
    user = store.get_user("admin@adflow.local")
    store.set_totp(user["email"], "JBSWY3DPEHPK3PXP")
    token = _csrf(client)
    denied = client.post("/settings", data={"csrf": token, "action": "totp"}, follow_redirects=True)
    assert denied.status_code == 200
    assert store.get_user(user["email"])["totp_secret"] == "JBSWY3DPEHPK3PXP"
    client.post("/settings", data={"csrf": token, "action": "totp", "enable": "1"})
    with client.session_transaction() as sess:
        assert "pending_totp" not in sess
        blob = str(sess)
    assert "JBSWY3DPEHPK3PXP" not in blob


def test_live_demo_license_is_not_announced_as_active(tmp_path, monkeypatch):
    monkeypatch.setenv("ADFLOW_MODE", "live")
    monkeypatch.setenv("ADFLOW_DATA", str(tmp_path))
    monkeypatch.setenv("ADFLOW_DB", str(tmp_path / "db.sqlite"))
    monkeypatch.setenv("ADFLOW_OPEN_MOCK", "0")
    monkeypatch.setenv("ADFLOW_HOST", "127.0.0.1")
    monkeypatch.delenv("ADFLOW_API_BASE", raising=False)
    monkeypatch.delenv("ADFLOW_AUTH_BASE", raising=False)
    monkeypatch.setenv("ADFLOW_ADMIN_PASSWORD", "LivePass@123")
    import app as app_module

    application = app_module.create_app(load_config(), start_scheduler=False)
    client = application.test_client()
    client.get("/login")
    with client.session_transaction() as sess:
        token = sess["csrf"]
    client.post("/login", data={"csrf": token, "email": "admin@adflow.local", "password": "LivePass@123"})
    with client.session_transaction() as sess:
        token = sess["csrf"]
    demo = (ROOT / "keys" / "demo-ai.adflow").read_text(encoding="utf-8")
    page = client.post("/license/activate", data={"csrf": token, "license_key": demo}, follow_redirects=True)
    text = page.get_data(as_text=True)
    assert "Đã kích hoạt" not in text
    assert application.extensions["adflow"]["public_key"].public_bytes_raw() == embedded_public_key().public_bytes_raw()
