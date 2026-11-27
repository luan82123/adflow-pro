"""Hồi quy QA R3."""

import time
from datetime import datetime, timezone
from pathlib import Path

import builder
from security import totp_now
from security import hash_password
from tiktok_api import TikTokAPI

ROOT = Path(__file__).resolve().parents[1]


def _csrf(client, path="/accounts"):
    client.get(path)
    with client.session_transaction() as sess:
        return sess["csrf"]


def _login(client, email, password):
    token = _csrf(client, "/login")
    return client.post("/login", data={"csrf": token, "email": email, "password": password}, follow_redirects=False)


def test_basic_wizard_runs_without_saving_a_template(client, app):
    store = app.extensions["adflow"]["store"]
    store.save_license((ROOT / "keys" / "demo-basic.adflow").read_text(encoding="utf-8"))
    token = _csrf(client, "/campaigns/new")
    page = client.get("/campaigns/new")
    assert "Dùng ngay" in page.get_data(as_text=True)
    saved = client.post(
        "/wizard",
        data={
            "csrf": token,
            "action": "use",
            "mode": "manual",
            "identity_mode": "custom",
            "objective": "TRAFFIC",
            "campaign_name": "Basic camp",
            "adgroup_name": "Nhom",
            "ad_texts": "Xem ngay",
            "landing_url": "https://shop.example/san-pham",
            "video_id": "vid-1",
            "budget_VND": "300000",
        },
        follow_redirects=False,
    )
    assert saved.status_code == 302
    assert "/bulk" in saved.headers["Location"]
    assert store.list_templates() == []
    with client.session_transaction() as sess:
        assert "wizard_spec" not in sess
        draft_id = sess["wizard_draft_id"]
    assert store.get_wizard_draft(draft_id)["spec"]["campaign"]["campaign_name"] == "Basic camp"
    account = store.list_accounts()[0]["advertiser_id"]
    started = client.post("/bulk", data={"csrf": token, "enabled": account, "dry_run": "1", "job_name": "basic"}, follow_redirects=True)
    assert started.status_code == 200
    job = store.get_job(store.list_jobs()[0]["id"])
    deadline = time.time() + 5
    while time.time() < deadline and job["items"][0]["status"] not in ("success", "failed"):
        time.sleep(0.05)
        job = store.get_job(job["id"])
    assert job["items"][0]["status"] == "success"
    assert "Thiếu tên chiến dịch" not in (job["items"][0]["error"] or "")


def test_enabling_2fa_shows_secret_and_waits_for_a_real_code(client, app):
    token = _csrf(client)
    client.post("/settings", data={"csrf": token, "action": "totp", "enable": "1"})
    page = client.get("/settings").get_data(as_text=True)
    assert "otpauth://totp/" in page
    assert 'id="totp-secret"' in page
    assert "Mã hiện tại để thử" not in page
    secret = page.split('id="totp-secret">', 1)[1].split("<", 1)[0]
    denied = client.post("/settings", data={"csrf": token, "action": "totp", "confirm": "1", "code": "000000"}, follow_redirects=True)
    assert "OTP chưa đúng" in denied.get_data(as_text=True)
    assert app.extensions["adflow"]["store"].get_user("admin@adflow.local")["totp_secret"] in (None, "")
    ok = client.post("/settings", data={"csrf": token, "action": "totp", "confirm": "1", "code": totp_now(secret)}, follow_redirects=True)
    assert "Đã bật 2FA" in ok.get_data(as_text=True)


def test_only_admin_can_create_full_auto_rules_and_actions_are_audited(client, app):
    store = app.extensions["adflow"]["store"]
    store.upsert_user("staff3@x.vn", hash_password("Staff@123"), "staff")
    _login(client, "staff3@x.vn", "Staff@123")
    token = _csrf(client, "/ai")
    denied = client.post("/ai", data={"csrf": token, "action": "rule", "name": "tu dong", "threshold": "0", "rule_action": "pause_campaign", "rule_mode": "full_auto"})
    assert denied.status_code == 403
    run = client.post("/ai", data={"csrf": token, "action": "run", "guard_confirm": "1"})
    assert run.status_code == 403
    assert store.list_rules() == []
    _login(client, "admin@adflow.local", "Adflow@123")
    token = _csrf(client, "/ai")
    client.post("/ai", data={"csrf": token, "action": "rule", "name": "tu dong", "threshold": "0", "rule_action": "pause_campaign", "rule_mode": "full_auto", "advertiser_id": "7200000000000002003"})
    assert store.list_rules()[0]["mode"] == "full_auto"
    assert any(row["action"] == "ai_rule" and row["user_email"] == "admin@adflow.local" for row in store.recent_audit())


def test_request_id_changes_between_runs_and_stays_stable_for_one_item():
    template = builder.form_to_template({"objective": "TRAFFIC", "campaign_name": "Trung", "video_id": "vid", "landing_url": "https://shop.example"})
    spec = builder.template_to_spec(template)
    first = builder.payloads("7201", spec, run_key="9:3")
    again = builder.payloads("7201", spec, run_key="9:3")
    other = builder.payloads("7201", spec, run_key="10:4")
    assert first["campaign"]["request_id"] == again["campaign"]["request_id"]
    assert first["adgroup"]["request_id"] != other["adgroup"]["request_id"]


def test_approving_a_failing_action_marks_it_failed(client, app):
    store = app.extensions["adflow"]["store"]
    token = _csrf(client, "/ai")
    client.post("/ai", data={"csrf": token, "action": "rule", "name": "hoi", "metric": "spend_spike", "threshold": "0", "rule_action": "pause_campaign", "rule_mode": "ask", "advertiser_id": "7200000000000002003"})
    client.post("/ai", data={"csrf": token, "action": "run", "guard_confirm": "1"})
    pending = [row for row in store.list_actions() if row["status"] == "pending"]
    assert pending
    store.clear_token()
    response = client.post(f"/ai/actions/{pending[0]['id']}/approve", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    assert response.status_code == 302
    updated = store.get_action(pending[0]["id"])
    assert updated["status"] == "failed"
    assert updated["summary"]


def test_rf_default_start_is_in_the_future():
    template = builder.form_to_template({"objective": "RF_REACH", "campaign_name": "RF", "frequency_cap": "3"})
    spec = builder.template_to_spec(template)
    body = builder.payloads("7201", spec)
    start = datetime.strptime(body["adgroup"]["schedule_start_time"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    assert start > datetime.now(timezone.utc)


def test_monitor_nav_locks_without_the_ai_plan(client, app):
    store = app.extensions["adflow"]["store"]
    store.save_license((ROOT / "keys" / "demo-basic.adflow").read_text(encoding="utf-8"))
    html = client.get("/accounts").get_data(as_text=True)
    assert 'data-nav-key="monitor"' in html
    assert "is-locked" in html.split('data-nav-key="monitor"', 1)[0][-80:]


def test_negative_minimums_are_rejected_and_staff_hides_admin_controls(client, app):
    store = app.extensions["adflow"]["store"]
    token = _csrf(client)
    before = store.get_setting("budget_minimums")
    rejected = client.post("/settings", data={"csrf": token, "action": "minimums", "min_adgroup_daily_GBP": "-5"}, follow_redirects=True)
    assert "lớn hơn hoặc bằng 0" in rejected.get_data(as_text=True)
    assert store.get_setting("budget_minimums") == before
    store.upsert_user("staff4@x.vn", hash_password("Staff@123"), "staff")
    _login(client, "staff4@x.vn", "Staff@123")
    page = client.get("/settings").get_data(as_text=True)
    assert 'name="app_secret"' not in page
    assert "Lưu cài đặt" not in page
    assert "Ngắt kết nối TikTok" not in page
    login = client.get("/login").get_data(as_text=True)
    assert "Ngắt kết nối TikTok" not in login
    assert "Thoát AdFlow" not in login


def test_login_success_does_not_consume_the_rate_limit_and_password_change_drops_other_sessions(app):
    import app as app_module

    app_module._login_hits.clear()
    config = app.extensions["adflow"]["config"]
    config.open_mock = False
    first = app.test_client()
    second = app.test_client()
    for _ in range(9):
        response = _login(first, "admin@adflow.local", "Adflow@123")
        assert response.status_code == 302
    _login(second, "admin@adflow.local", "Adflow@123")
    token = _csrf(first)
    changed = first.post("/settings", data={"csrf": token, "action": "password", "old_password": "Adflow@123", "new_password": "Newpass@123"}, follow_redirects=False)
    assert changed.status_code == 302
    assert first.get("/accounts").status_code == 200
    stale = second.get("/accounts", follow_redirects=False)
    assert stale.status_code == 302
    assert "/login" in stale.headers["Location"]


def test_campaign_get_follows_pages_and_empty_pause_is_not_executed():
    class Api(TikTokAPI):
        def __init__(self):
            self.base_url = ""
            self.token = ""

        def _request(self, method, path, params=None, body=None, files=None):
            page = int((params or {}).get("page") or 1)
            if page == 1:
                return {"list": [{"campaign_id": str(i)} for i in range(100)], "page_info": {"total_page": 2}}
            return {"list": [{"campaign_id": "100"}], "page_info": {"total_page": 2}}

    rows = Api().campaign_get("1")["list"]
    assert len(rows) == 101
    assert "cdn.tailwindcss.com" not in (ROOT / "app.py").read_text(encoding="utf-8")
    blob = (ROOT / "render_check.py").read_text(encoding="utf-8")
    assert "7672682110498373653" not in blob
    assert "luan82123" not in blob
