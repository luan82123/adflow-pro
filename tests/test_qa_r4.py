"""Hồi quy QA R4."""

from security import hash_password, totp_now


def _csrf(client, path="/accounts"):
    client.get(path)
    with client.session_transaction() as sess:
        return sess["csrf"]


def _login(client, email, password, code=""):
    token = _csrf(client, "/login")
    return client.post("/login", data={"csrf": token, "email": email, "password": password, "code": code}, follow_redirects=False)


def test_large_wizard_draft_stays_on_the_server_and_a_missing_draft_does_not_run(client, app):
    store = app.extensions["adflow"]["store"]
    token = _csrf(client, "/campaigns/new")
    short = {
        "csrf": token,
        "action": "use",
        "mode": "manual",
        "identity_mode": "custom",
        "objective": "TRAFFIC",
        "campaign_name": "QA-SHORT",
        "ad_texts": "Ngan",
        "landing_url": "https://shop.example/a",
        "video_id": "vid-1",
        "budget_VND": "300000",
    }
    assert client.post("/wizard", data=short, follow_redirects=False).status_code == 302
    with client.session_transaction() as sess:
        assert "wizard_spec" not in sess
        draft_id = sess["wizard_draft_id"]
    long_text = "\n".join("N" * 90 for _ in range(34))
    long_form = dict(short, campaign_name="QA-LONG", ad_texts=long_text)
    assert client.post("/wizard", data=long_form, follow_redirects=False).status_code == 302
    with client.session_transaction() as sess:
        assert sess["wizard_draft_id"] != draft_id
        draft_id = sess["wizard_draft_id"]
        assert "N" * 90 not in str(sess)
    account = store.list_accounts()[0]["advertiser_id"]
    started = client.post("/bulk", data={"csrf": token, "enabled": account, "dry_run": "1"}, follow_redirects=False)
    job = store.get_job(int(started.headers["Location"].rstrip("/").split("/")[-1]))
    assert job["spec"]["campaign"]["campaign_name"] == "QA-LONG"
    store._write("DELETE FROM wizard_drafts WHERE id = ?", (draft_id,))
    before = len(store.list_jobs())
    missing = client.post("/bulk", data={"csrf": token, "enabled": account, "action": "run", "guard_confirm": "1"}, follow_redirects=True)
    assert "Không còn mẫu nháp" in missing.get_data(as_text=True)
    assert len(store.list_jobs()) == before


def test_ai_failure_is_visible_and_telegram_is_told(client, app, monkeypatch):
    notes = []
    monkeypatch.setattr("monitor.send_telegram_message", lambda *args, **kwargs: notes.append(args[2] if len(args) > 2 else kwargs.get("text")) or {"ok": True})
    monkeypatch.setenv("ADFLOW_TELEGRAM_SECRET", "hook-secret")
    monkeypatch.setenv("ADFLOW_TELEGRAM_CHAT_ID", "42")
    monkeypatch.setenv("ADFLOW_TELEGRAM_BOT_TOKEN", "bot")
    store = app.extensions["adflow"]["store"]
    token = _csrf(client, "/ai")
    client.post("/ai", data={"csrf": token, "action": "rule", "name": "hoi", "metric": "cpa", "threshold": "-1", "rule_action": "pause_campaign", "rule_mode": "ask", "advertiser_id": "7200000000000002003"})
    client.post("/ai", data={"csrf": token, "action": "run", "guard_confirm": "1"})
    store.clear_token()
    pending = [row for row in store.list_actions() if row["status"] == "pending"][0]
    hook = client.post(
        "/telegram/webhook",
        json={"callback_query": {"id": "c1", "data": f"approve:{pending['id']}", "from": {"id": 1}, "message": {"chat": {"id": "42"}}}},
        headers={"X-Telegram-Bot-Api-Secret-Token": "hook-secret"},
    )
    assert hook.status_code == 200
    failed = store.get_action(pending["id"])
    assert failed["status"] == "failed"
    assert failed["summary"] in client.get("/ai").get_data(as_text=True)
    assert any("thất bại" in (note or "") for note in notes)


def test_stopall_without_a_token_is_not_reported_as_stopped(client, app, monkeypatch):
    monkeypatch.setenv("ADFLOW_TELEGRAM_SECRET", "hook-secret")
    monkeypatch.setenv("ADFLOW_TELEGRAM_CHAT_ID", "42")
    app.extensions["adflow"]["store"].clear_token()
    response = client.post(
        "/telegram/webhook",
        json={"message": {"text": "/stopall", "chat": {"id": "42"}, "from": {"id": 1}}},
        headers={"X-Telegram-Bot-Api-Secret-Token": "hook-secret"},
    )
    body = response.get_json()
    assert body["stopped"] is False
    assert body["errors"]


def test_logout_revokes_the_old_cookie(app):
    app.extensions["adflow"]["config"].open_mock = False
    first = app.test_client()
    _login(first, "admin@adflow.local", "Adflow@123")
    with first.session_transaction() as sess:
        stolen = dict(sess)
    token = _csrf(first)
    assert first.post("/logout", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False).status_code == 302
    second = app.test_client()
    with second.session_transaction() as sess:
        sess.update(stolen)
    replay = second.get("/settings", follow_redirects=False)
    assert replay.status_code == 302
    assert "/login" in replay.headers["Location"]


def test_blank_2fa_code_is_not_a_failed_attempt(app):
    import app as app_module

    app_module._login_hits.clear()
    config = app.extensions["adflow"]["config"]
    config.open_mock = False
    store = app.extensions["adflow"]["store"]
    store.set_totp("admin@adflow.local", "JBSWY3DPEHPK3PXP")
    client = app.test_client()
    for _ in range(3):
        waiting = _login(client, "admin@adflow.local", "Adflow@123", code="")
        assert waiting.status_code == 401
    for _ in range(7):
        wrong = _login(client, "admin@adflow.local", "nope")
        assert wrong.status_code == 401
    ok = _login(client, "admin@adflow.local", "Adflow@123", code=totp_now("JBSWY3DPEHPK3PXP"))
    assert ok.status_code == 302


def test_staff_monitor_hides_admin_buttons_and_notify_only_is_not_executed(client, app):
    store = app.extensions["adflow"]["store"]
    store.upsert_user("staff5@x.vn", hash_password("Staff@123"), "staff")
    store.add_action({"rule_id": 1, "advertiser_id": "1", "status": "pending", "mode": "ask", "summary": "cho duyet", "diagnosis": "x", "payload": {}})
    _login(client, "staff5@x.vn", "Staff@123")
    page = client.get("/ai").get_data(as_text=True)
    assert "Lưu trần" not in page
    assert "Bỏ dừng" not in page
    assert ">Duyệt<" not in page
    _login(client, "admin@adflow.local", "Adflow@123")
    token = _csrf(client, "/ai")
    client.post("/ai", data={"csrf": token, "action": "rule", "name": "bao", "metric": "cpa", "threshold": "-1", "rule_action": "notify_only", "rule_mode": "full_auto", "advertiser_id": "7200000000000002007"})
    client.post("/ai", data={"csrf": token, "action": "run", "guard_confirm": "1"})
    noted = [row for row in store.list_actions() if row["status"] == "notified"]
    assert noted
    assert noted[0]["status"] != "executed"


def test_basic_copy_and_bad_thresholds(client, app):
    from pathlib import Path

    store = app.extensions["adflow"]["store"]
    store.save_license((Path(__file__).resolve().parents[1] / "keys" / "demo-basic.adflow").read_text(encoding="utf-8"))
    page = client.get("/campaigns/new").get_data(as_text=True)
    assert "Lưu mẫu xong" not in page
    assert "không lưu mẫu" in page
    token = _csrf(client)
    before = store.get_setting("budget_minimums")
    saved = client.post("/settings", data={"csrf": token, "action": "minimums", "min_campaign_daily_USD": "abc"}, follow_redirects=True)
    assert "phải là số" in saved.get_data(as_text=True)
    assert store.get_setting("budget_minimums") == before
    infinite = client.post("/settings", data={"csrf": token, "action": "minimums", "min_campaign_daily_USD": "inf"}, follow_redirects=True)
    assert "hữu hạn" in infinite.get_data(as_text=True)
