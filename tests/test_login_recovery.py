"""Đặt lại mật khẩu quản trị trên console, không mở server và không in mật khẩu."""

import logging
import sys
from pathlib import Path

import pytest

from security import hash_password, verify_password

ROOT = Path(__file__).resolve().parents[1]
SECRET = "UniquePass99"


def _csrf(client):
    client.get("/login")
    with client.session_transaction() as sess:
        return sess["csrf"]


def _reset(app, monkeypatch, passwords, email=None):
    import app as app_module

    answers = iter(passwords)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    if email is None:
        return app_module.reset_admin_password(app.extensions["adflow"]["config"])
    return app_module.reset_admin_password(app.extensions["adflow"]["config"], ask_email=lambda prompt="": email)


def test_reset_replaces_the_hash_and_writes_an_audit_row(app, monkeypatch, capsys):
    store = app.extensions["adflow"]["store"]
    before = store.get_user("admin@adflow.local")["password_hash"]
    code = _reset(app, monkeypatch, [SECRET, SECRET])
    captured = capsys.readouterr()
    user = store.get_user("admin@adflow.local")
    assert code == 0
    assert user["password_hash"] != before
    assert verify_password(SECRET, user["password_hash"])
    assert SECRET not in user["password_hash"]
    assert "Đã đặt lại mật khẩu quản trị." in captured.out
    assert SECRET not in captured.out
    assert SECRET not in captured.err
    audits = [row for row in store.recent_audit() if row["action"] == "reset_admin_password"]
    assert len(audits) == 1
    assert SECRET not in (audits[0].get("detail") or "")


def test_reset_enforces_the_welcome_password_rule(app, monkeypatch, capsys):
    store = app.extensions["adflow"]["store"]
    before = store.get_user("admin@adflow.local")["password_hash"]
    rejected = [
        ["short1", "short1"],
        ["abcdefghij", "abcdefghij"],
        ["1234567890", "1234567890"],
        ["admin@adflow.local", "admin@adflow.local"],
        ["Adflow@123", "Adflow@123"],
        [SECRET, "OtherPass99"],
    ]
    for pair in rejected:
        assert _reset(app, monkeypatch, pair) == 1
        assert store.get_user("admin@adflow.local")["password_hash"] == before
    captured = capsys.readouterr()
    assert SECRET not in captured.out
    assert "Adflow@123" not in captured.out
    assert "Đã đặt lại" not in captured.out


def test_reset_invalidates_the_existing_session(client, app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    token = _csrf(client)
    logged = client.post("/login", data={"csrf": token, "email": "admin@adflow.local", "password": "Adflow@123"})
    assert logged.status_code == 302
    config = app.extensions["adflow"]["config"]
    config.open_mock = False
    assert client.get("/settings").status_code == 200
    before = int(store.get_user("admin@adflow.local")["session_epoch"] or 0)
    assert _reset(app, monkeypatch, [SECRET, SECRET]) == 0
    assert int(store.get_user("admin@adflow.local")["session_epoch"] or 0) == before + 1
    again = client.get("/settings")
    assert again.status_code == 302
    assert "/login" in again.headers["Location"]


def test_reset_output_and_logs_do_not_echo_the_password(app, monkeypatch, capsys, caplog):
    with caplog.at_level(logging.DEBUG):
        assert _reset(app, monkeypatch, [SECRET, SECRET]) == 0
    captured = capsys.readouterr()
    blob = captured.out + captured.err + caplog.text
    assert SECRET not in blob
    assert "Đã đặt lại mật khẩu quản trị." in captured.out
    assert "Không đặt lại được mật khẩu." not in captured.out


def test_several_admins_need_an_email_and_only_that_account_changes(app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    store.upsert_user("owner@shop.vn", hash_password("Oldpass@123"), "admin")
    assert _reset(app, monkeypatch, [SECRET, SECRET], email="missing@shop.vn") == 1
    assert verify_password("Oldpass@123", store.get_user("owner@shop.vn")["password_hash"])
    assert _reset(app, monkeypatch, [SECRET, SECRET], email="owner@shop.vn") == 0
    assert verify_password(SECRET, store.get_user("owner@shop.vn")["password_hash"])
    assert verify_password("Adflow@123", store.get_user("admin@adflow.local")["password_hash"])


def test_live_default_password_points_at_the_reset_command(tmp_path, monkeypatch):
    monkeypatch.setenv("ADFLOW_MODE", "live")
    monkeypatch.setenv("ADFLOW_DATA", str(tmp_path))
    monkeypatch.setenv("ADFLOW_DB", str(tmp_path / "adflow.db"))
    monkeypatch.setenv("ADFLOW_OPEN_MOCK", "0")
    monkeypatch.setenv("ADFLOW_HOST", "127.0.0.1")
    monkeypatch.delenv("ADFLOW_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("ADFLOW_API_BASE", raising=False)
    monkeypatch.delenv("ADFLOW_AUTH_BASE", raising=False)
    from appconfig import load_config
    import app as app_module

    application = app_module.create_app(load_config(), start_scheduler=False)
    client = application.test_client()
    token = _csrf(client)
    page = client.post("/login", data={"csrf": token, "email": "admin@adflow.local", "password": "Adflow@123"})
    body = page.get_data(as_text=True)
    assert page.status_code == 401
    assert "AdFlowPro.exe --reset-admin-password" in body
    assert "Đặt lại mật khẩu quản trị" in body
    assert "Adflow@123" not in body


def test_frozen_exe_argument_reaches_reset_and_does_not_start_the_server(app, monkeypatch, capsys):
    import app as app_module

    sold = (ROOT / "AdFlow.sold.spec").read_text(encoding="utf-8")
    assert '["app.py"]' in sold
    assert "console=True" in sold
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "argv", ["AdFlowPro.exe", "--reset-admin-password"])

    def refuse(*args, **kwargs):
        raise AssertionError("server started")

    monkeypatch.setattr(app_module, "create_app", refuse)
    monkeypatch.setattr(app_module, "ensure_mock", refuse)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": SECRET)
    with pytest.raises(SystemExit) as caught:
        app_module.main(None)
    assert caught.value.code == 0
    captured = capsys.readouterr()
    assert SECRET not in captured.out
    assert SECRET not in captured.err
    assert "Đã đặt lại mật khẩu quản trị." in captured.out


def test_live_lock_audit_is_written_only_when_the_state_changes(app):
    jobs = app.extensions["adflow"]["jobs"]
    store = app.extensions["adflow"]["store"]
    jobs._live_lock_note("720", "campaign", "c1", "locked")
    jobs._live_lock_note("720", "campaign", "c1", "locked")
    rows = [row for row in store.recent_audit() if row["action"] == "live_write_locked"]
    assert len(rows) == 1
    changes = [row for row in store.list_changes({}) if row.get("outcome") == "blocked" and row.get("object_id") == "c1"]
    assert len(changes) == 1
    jobs._clear_live_lock_note("720", "campaign", "c1")
    jobs._live_lock_note("720", "campaign", "c1", "locked")
    rows = [row for row in store.recent_audit() if row["action"] == "live_write_locked"]
    assert len(rows) == 2
