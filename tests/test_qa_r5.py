"""Hồi quy QA R5."""

import builder
from security import hash_password


def _csrf(client, path="/accounts"):
    client.get(path)
    with client.session_transaction() as sess:
        return sess["csrf"]


def test_logout_button_is_in_the_header_for_every_role(client, app):
    open_mock = client.get("/accounts").get_data(as_text=True)
    assert 'action="/logout"' not in open_mock
    token = _csrf(client, "/login")
    client.post("/login", data={"csrf": token, "email": "admin@adflow.local", "password": "Adflow@123"})
    admin = client.get("/accounts").get_data(as_text=True)
    assert 'action="/logout"' in admin
    assert "Đăng xuất" in admin
    # Ngắt kết nối không còn ở thanh trên cùng (dễ bấm nhầm khi muốn thoát app); thay bằng chip trạng thái dẫn tới Cài đặt.
    assert 'action="/quit"' not in admin
    assert "data-conn-chip" in admin
    assert "mọi thiết bị" in admin
    store = app.extensions["adflow"]["store"]
    store.upsert_user("staff6@x.vn", hash_password("Staff@123"), "staff")
    token = _csrf(client, "/login")
    client.post("/login", data={"csrf": token, "email": "staff6@x.vn", "password": "Staff@123"})
    staff = client.get("/accounts").get_data(as_text=True)
    assert 'action="/logout"' in staff
    assert "Đăng xuất" in staff
    assert 'action="/quit"' not in staff
    login = client.get("/login").get_data(as_text=True)
    assert 'action="/logout"' not in login


def test_job_creation_deletes_the_draft_and_old_drafts_are_purged(client, app):
    store = app.extensions["adflow"]["store"]
    spec = builder.empty_spec()
    spec["campaign"]["campaign_name"] = "Don"
    spec["campaign"]["objective_type"] = "TRAFFIC"
    spec["adgroup"]["adgroup_name"] = "Nhom"
    spec["ad"]["ad_texts"] = ["x"]
    spec["ad"]["display_name"] = "AdFlow"
    spec["ad"]["identity_type"] = "CUSTOMIZED_USER"
    spec["ad"]["video_id"] = "v"
    spec["ad"]["landing_page_url"] = "https://example.com"
    spec["campaign"]["budget"] = 300000
    spec["adgroup"]["budget"] = 300000
    store.save_wizard_draft("keep", spec, "Don", "admin@adflow.local")
    store.save_wizard_draft("stale", spec, "Cu", "admin@adflow.local")
    store._write("UPDATE wizard_drafts SET updated_at = ? WHERE id = ?", ("2000-01-01 00:00:00", "stale"))
    assert store.purge_wizard_drafts(24) >= 1
    assert store.get_wizard_draft("stale") is None
    assert store.get_wizard_draft("keep")
    token = _csrf(client)
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = "keep"
        sess["csrf"] = token
    account = store.list_accounts()[0]["advertiser_id"]
    checked = client.post("/bulk", data={"csrf": token, "enabled": account, "dry_run": "1"}, follow_redirects=False)
    assert checked.status_code == 302
    assert store.get_wizard_draft("keep")
    started = client.post("/bulk", data={"csrf": token, "enabled": account, "action": "run", "guard_confirm": "1"}, follow_redirects=False)
    assert started.status_code == 302
    assert "/jobs/" in started.headers["Location"]
    assert store.get_wizard_draft("keep") is None


def test_more_than_50_creatives_is_rejected():
    spec = builder.empty_spec()
    spec["campaign"]["campaign_name"] = "Nhieu"
    spec["campaign"]["objective_type"] = "TRAFFIC"
    spec["adgroup"]["adgroup_name"] = "Nhom"
    spec["ad"]["ad_texts"] = [f"dong {i}" for i in range(51)]
    spec["ad"]["display_name"] = "AdFlow"
    spec["ad"]["identity_type"] = "CUSTOMIZED_USER"
    spec["ad"]["video_id"] = "v"
    spec["ad"]["landing_page_url"] = "https://example.com"
    errors = builder.validate(spec)
    assert any("50" in item for item in errors)
    spec["ad"]["ad_texts"] = [f"dong {i}" for i in range(50)]
    assert not any("50 nội dung" in item for item in builder.validate(spec))


def test_telegram_warning_only_when_partially_enabled(monkeypatch):
    monkeypatch.delenv("ADFLOW_TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("ADFLOW_TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.delenv("ADFLOW_TELEGRAM_SECRET", raising=False)
    from app import telegram_config_warning

    assert telegram_config_warning() == ""
    monkeypatch.setenv("ADFLOW_TELEGRAM_BOT_TOKEN", "bot")
    text = telegram_config_warning()
    assert "ADFLOW_TELEGRAM_CHAT_ID" in text
    assert "ADFLOW_TELEGRAM_SECRET" in text
