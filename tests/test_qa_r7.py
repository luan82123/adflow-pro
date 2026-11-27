"""Hồi quy QA R7: tạo thật đồng thời chỉ được một chiến dịch."""

import threading
import time

import builder
from tiktok_api import TikTokAPI


def _csrf(client, path="/accounts"):
    client.get(path)
    with client.session_transaction() as sess:
        return sess["csrf"]


def _spec(name: str) -> dict:
    spec = builder.empty_spec()
    spec["campaign"]["campaign_name"] = name
    spec["campaign"]["objective_type"] = "TRAFFIC"
    spec["adgroup"]["adgroup_name"] = "Nhom"
    spec["ad"]["ad_texts"] = ["x"]
    spec["ad"]["display_name"] = "AdFlow"
    spec["ad"]["identity_type"] = "CUSTOMIZED_USER"
    spec["ad"]["video_id"] = "v"
    spec["ad"]["landing_page_url"] = "https://example.com"
    spec["campaign"]["budget"] = 300000
    spec["adgroup"]["budget"] = 300000
    return spec


def _wait(store, job_id: int) -> dict:
    deadline = time.time() + 5
    while time.time() < deadline:
        job = store.get_job(job_id)
        if job and job["status"] in ("success", "failed", "partial"):
            return job
        time.sleep(0.05)
    return store.get_job(job_id)


def _fire(app, path: str, token: str, draft_id: str, count: int, account: str = "") -> None:
    barrier = threading.Barrier(count)
    errors = []

    def hit():
        local = app.test_client()
        with local.session_transaction() as sess:
            sess["wizard_draft_id"] = draft_id
            sess["csrf"] = token
        data = {"csrf": token, "action": "run", "guard_confirm": "1"}
        if account:
            data["enabled"] = account
        try:
            barrier.wait(3)
            local.post(path, data=data, follow_redirects=False)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=hit) for _ in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert not errors


def _campaigns_named(app, store, advertiser_id: str, name: str) -> int:
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())
    rows = api.campaign_get(advertiser_id).get("list") or []
    return sum(1 for row in rows if str(row.get("campaign_name") or "") == name or str(row.get("campaign_name") or "").startswith(name + " #"))


def test_concurrent_real_runs_create_one_campaign_each_path(client, app):
    store = app.extensions["adflow"]["store"]
    account = store.list_accounts()[0]["advertiser_id"]
    token = _csrf(client)

    store.save_wizard_draft("race-job", _spec("RaceJob"), "RaceJob", "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = "race-job"
        sess["csrf"] = token
    dry = client.post("/bulk", data={"csrf": token, "enabled": account, "dry_run": "1"}, follow_redirects=False)
    dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, dry_id)["status"] == "success"
    before = len(store.list_jobs())
    _fire(app, f"/jobs/{dry_id}/run-real", token, "race-job", 3, account)
    real = [job for job in store.list_jobs() if not job["dry_run"]]
    assert len(real) == 1
    assert len(store.list_jobs()) == before + 1
    assert _wait(store, real[0]["id"])["status"] == "success"
    assert _campaigns_named(app, store, account, "RaceJob") == 1
    page = client.get(f"/jobs/{dry_id}").get_data(as_text=True)
    assert "Tạo thật cho các TK đạt" not in page
    assert "Đã tạo thật" in page

    store.save_wizard_draft("race-bulk", _spec("RaceBulk"), "RaceBulk", "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = "race-bulk"
        sess["csrf"] = token
    before = len([job for job in store.list_jobs() if not job["dry_run"]])
    _fire(app, "/bulk", token, "race-bulk", 3, account)
    created = [job for job in store.list_jobs() if not job["dry_run"]]
    assert len(created) == before + 1
    newest = max(created, key=lambda job: job["id"])
    assert _wait(store, newest["id"])["status"] == "success"
    assert _campaigns_named(app, store, account, "RaceBulk") == 1


def test_upgraded_session_keeps_logout_and_notify_clears_telegram_error(client, app, monkeypatch):
    app.extensions["adflow"]["config"].open_mock = False
    store = app.extensions["adflow"]["store"]
    user = store.get_user("admin@adflow.local")
    with client.session_transaction() as sess:
        sess["user_id"] = user["id"]
        sess["auth_epoch"] = int(user.get("session_epoch") or 0)
        sess.pop("logged_in", None)
    page = client.get("/accounts").get_data(as_text=True)
    assert "Đăng xuất" in page

    monkeypatch.setenv("ADFLOW_TELEGRAM_BOT_TOKEN", "bot")
    monkeypatch.setenv("ADFLOW_TELEGRAM_CHAT_ID", "9")
    monkeypatch.setattr("monitor.notify_telegram", lambda *args, **kwargs: {"ok": True})
    store.set_setting("telegram_last_error", "lỗi cũ")
    token = page  # csrf already in session from the get above
    with client.session_transaction() as sess:
        token = sess["csrf"]
    client.post(
        "/ai",
        data={"csrf": token, "action": "rule", "name": "bao", "metric": "cpa", "threshold": "-1", "rule_action": "notify_only", "rule_mode": "ask", "advertiser_id": account_id(store)},
    )
    client.post("/ai", data={"csrf": token, "action": "run", "guard_confirm": "1"})
    assert store.get_setting("telegram_last_error") == ""


def account_id(store) -> str:
    return store.list_accounts()[0]["advertiser_id"]
