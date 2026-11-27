"""R32: trang xác nhận đổi mode, nhãn truy cập, và host auth nằm trong allowlist."""

from appconfig import LIVE_API, LIVE_AUTH, SANDBOX_API, SANDBOX_AUTH, ConfigError, load_config
from tests.test_qa_r18 import _csrf
from tests.test_qa_r25 import A
from tests.test_sandbox import _as_admin
from tiktok_api import TikTokAPI, TikTokError, note_status_write, operation_status_of


def test_mode_switch_confirms_on_a_page_in_both_directions(app, client):
    store = app.extensions["adflow"]["store"]
    config = app.extensions["adflow"]["config"]
    client.get("/settings")
    store.save_token("live-secret", ["222"], ["ads"])
    store.save_token("sandbox-secret", ["111"], "sandbox")
    config.mode = "sandbox"
    settings = client.get("/settings").get_data(as_text=True)
    assert "event.submitter" in settings
    assert "activeElement" not in settings
    assert ".toLowerCase()" in settings
    token = _csrf(client)
    ask = client.post("/mode", data={"csrf": token, "app_mode": "LIVE"})
    assert ask.status_code == 200
    body = ask.get_data(as_text=True)
    assert "Xác nhận chuyển sang Live" in body
    assert "Huỷ" in body
    assert 'name="confirm" value="1"' in body
    assert config.mode == "sandbox"
    done = client.post("/mode", data={"csrf": token, "app_mode": "live", "confirm": "1"}, follow_redirects=False)
    assert done.status_code == 302
    assert config.mode == "live"
    assert store.read_token("live") == "live-secret"
    assert store.read_token("sandbox") == "sandbox-secret"
    back = client.post("/mode", data={"csrf": token, "app_mode": "Sandbox"})
    assert "Xác nhận chuyển sang Sandbox" in back.get_data(as_text=True)
    assert config.mode == "live"
    client.post("/mode", data={"csrf": token, "app_mode": "sandbox", "confirm": "1", "cancel": "1"}, follow_redirects=False)
    assert config.mode == "live"
    confirmed = client.post(
        "/mode",
        data={"csrf": token, "app_mode": "sandbox", "confirm": "1"},
        headers={"Referer": "http://localhost/mode"},
        follow_redirects=True,
    )
    assert confirmed.status_code == 200
    assert "Method Not Allowed" not in confirmed.get_data(as_text=True)
    assert "Đã chuyển chế độ" in confirmed.get_data(as_text=True)
    assert config.mode == "sandbox"
    assert store.read_token("sandbox") == "sandbox-secret"
    assert store.read_token("live") == "live-secret"


def test_settings_and_sandbox_token_inputs_have_accessible_names(app, client):
    html = client.get("/settings").get_data(as_text=True)
    assert 'for="settings-app-id"' in html and 'id="settings-app-id"' in html
    assert 'aria-label="Ngân sách tối thiểu' in html
    assert 'name="email"' in html and 'aria-label="Email"' in html
    config = app.extensions["adflow"]["config"]
    config.mode = "sandbox"
    _as_admin(client, app.extensions["adflow"]["store"])
    page = client.get("/sandbox/token").get_data(as_text=True)
    assert 'for="sandbox-access-token"' in page and 'id="sandbox-access-token"' in page
    assert 'for="sandbox-advertiser-ids"' in page and 'id="sandbox-advertiser-ids"' in page


def test_auth_and_api_hosts_are_allowlisted(monkeypatch, tmp_path):
    monkeypatch.setenv("ADFLOW_DATA", str(tmp_path))
    monkeypatch.setenv("ADFLOW_DB", str(tmp_path / "adflow.db"))
    monkeypatch.setenv("ADFLOW_MODE", "sandbox")
    monkeypatch.setenv("ADFLOW_API_BASE", SANDBOX_API)
    monkeypatch.setenv("ADFLOW_AUTH_BASE", "https://evil.example/portal/auth")
    try:
        load_config()
        raise AssertionError("sandbox auth phải từ chối")
    except ConfigError as exc:
        assert "sandbox-ads.tiktok.com" in str(exc)
    monkeypatch.setenv("ADFLOW_AUTH_BASE", SANDBOX_AUTH)
    sandbox = load_config()
    assert sandbox.auth_base == SANDBOX_AUTH.rstrip("/")
    assert sandbox.api_base == SANDBOX_API.rstrip("/")
    monkeypatch.setenv("ADFLOW_MODE", "live")
    monkeypatch.setenv("ADFLOW_API_BASE", LIVE_API)
    monkeypatch.setenv("ADFLOW_AUTH_BASE", "https://sandbox-ads.tiktok.com/portal/auth")
    try:
        load_config()
        raise AssertionError("live auth phải từ chối")
    except ConfigError as exc:
        assert "business-api.tiktok.com" in str(exc)
    monkeypatch.setenv("ADFLOW_AUTH_BASE", LIVE_AUTH)
    live = load_config()
    assert live.auth_base == LIVE_AUTH.rstrip("/")
    assert live.api_base == LIVE_API.rstrip("/")


def test_rule_just_sent_window_does_not_hide_opposite_get(monkeypatch):
    monkeypatch.setattr("tiktok_api._status_lag", lambda: 60.0)
    note_status_write("campaign", ["CAM-R32-OFF"], "DISABLE")
    assert operation_status_of({"campaign_id": "CAM-R32-OFF", "operation_status": "ENABLE"}) == "ENABLE"
    note_status_write("adgroup", ["ADG-R32-ON"], "ENABLE")
    assert operation_status_of({"adgroup_id": "ADG-R32-ON", "operation_status": "DISABLE"}) == "DISABLE"
    note_status_write("campaign", ["CAM-R32-DEL"], "DELETE")
    assert operation_status_of({"campaign_id": "CAM-R32-DEL", "operation_status": "ENABLE"}) == "ENABLE"
    assert operation_status_of({"campaign_id": "CAM-R32-DEL", "operation_status": "DISABLE"}) == "DELETE"


def test_rule_get_error_does_not_clear_late_state(app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    created = {"campaign_id": "C-R32", "adgroup_id": "G-R32", "ad_ids": ["A-R32"]}
    store.schedule_late_reconcile("r32", A, 1, 0, "manual", {"mode": "", "campaign": {}, "adgroup": {}, "ad": {}}, created, True, 60)

    def boom(self, *args, **kwargs):
        raise TikTokError("không đọc được")

    monkeypatch.setattr(TikTokAPI, "campaign_get", boom)
    app.extensions["adflow"]["jobs"].reconcile_late()
    row = store.get_late_reconcile("r32", A)
    assert row["created"]["campaign_id"] == "C-R32"
    assert row["created"]["adgroup_id"] == "G-R32"
    assert row["created"]["ad_ids"] == ["A-R32"]
    assert int(row["arm_enable"]) == 1
