"""Hồi quy QA R6."""

import time

import builder
from app import report_telegram_failure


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


def test_both_real_paths_consume_the_draft(client, app):
    store = app.extensions["adflow"]["store"]
    account = store.list_accounts()[0]["advertiser_id"]
    token = _csrf(client)

    store.save_wizard_draft("from-job", _spec("Tu job"), "Tu job", "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = "from-job"
        sess["csrf"] = token
    dry = client.post("/bulk", data={"csrf": token, "enabled": account, "dry_run": "1"}, follow_redirects=False)
    dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, dry_id)["status"] == "success"
    assert store.get_wizard_draft("from-job")
    promoted = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    assert promoted.status_code == 302
    assert store.get_wizard_draft("from-job") is None
    before = len(store.list_jobs())
    again = client.post("/bulk", data={"csrf": token, "enabled": account, "action": "run", "guard_confirm": "1"}, follow_redirects=True)
    assert "Không còn mẫu nháp" in again.get_data(as_text=True)
    assert len(store.list_jobs()) == before
    second = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    second_text = second.get_data(as_text=True)
    assert "chưa có chiến dịch" in second_text or "Đang chờ request trước đó" in second_text
    assert len(store.list_jobs()) == before

    store.save_wizard_draft("from-bulk", _spec("Tu bulk"), "Tu bulk", "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = "from-bulk"
        sess["csrf"] = token
    first = client.post("/bulk", data={"csrf": token, "enabled": account, "action": "run", "guard_confirm": "1"}, follow_redirects=False)
    assert "/jobs/" in first.headers["Location"]
    assert store.get_wizard_draft("from-bulk") is None
    after = len(store.list_jobs())
    repeat = client.post("/bulk", data={"csrf": token, "enabled": account, "action": "run", "guard_confirm": "1"}, follow_redirects=True)
    assert "Không còn mẫu nháp" in repeat.get_data(as_text=True)
    assert len(store.list_jobs()) == after


def test_telegram_send_errors_are_logged_and_shown(client, app, caplog):
    import logging

    store = app.extensions["adflow"]["store"]
    with caplog.at_level(logging.WARNING, logger="adflow"):
        report_telegram_failure(store, OSError("network down"))
    assert "network down" in caplog.text
    page = client.get("/settings").get_data(as_text=True)
    assert "Telegram không gửi được" in page
    assert "network down" in page


def test_open_mock_without_login_hides_logout(client):
    page = client.get("/accounts").get_data(as_text=True)
    assert "Đăng xuất" not in page
