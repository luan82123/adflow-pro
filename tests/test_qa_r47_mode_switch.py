"""QA R47: chuyển chế độ giữa lúc tạo không được nhân đôi chiến dịch."""

import threading
import time
from datetime import datetime, timedelta

import appconfig
import bulk as bulk_mod
from appconfig import env, normalize_telegram_api
from tests.test_qa_r18 import _csrf, _spec
from tests.test_qa_r25 import A
from tiktok_api import TikTokAPI, note_status_write, recent_status


def test_hot_switch_to_live_blocks_the_other_worker_and_does_not_create(app, monkeypatch):
    monkeypatch.setenv("ADFLOW_HEARTBEAT_STALE", "0.2")
    monkeypatch.setenv("ADFLOW_INFLIGHT_WAIT", "0.2")
    store = app.extensions["adflow"]["store"]
    config = app.extensions["adflow"]["config"]
    config.mode = "mock"
    spec = _spec("R47DUP")
    job_a = store.create_job("R47A", spec, [{"advertiser_id": A, "overrides": {}}], dry_run=False, launch_version="r47")
    job_b = store.create_job("R47B", spec, [{"advertiser_id": A, "overrides": {}}], dry_run=False, launch_version="r47")
    fresh = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")
    store._write(
        "INSERT INTO launch_claims (version_id, advertiser_id, status, job_id, campaign_id, adgroup_id, ad_id, updated_at, inflight_job, heartbeat_at, late_until) "
        "VALUES ('r47', ?, 'pending', ?, '', '', '', ?, ?, ?, '')",
        (A, job_a, fresh, job_a, fresh),
    )
    creates: list[str] = []

    def create(self, body):
        creates.append(str(body.get("campaign_name") or ""))
        return {"campaign_id": "SHOULD-NOT"}

    monkeypatch.setattr(TikTokAPI, "campaign_create", create)
    origin = time.time()
    clock = {"t": origin, "fast": False}
    entered = threading.Event()
    release = threading.Event()

    def fake_time():
        return clock["t"]

    def fake_sleep(seconds):
        if not clock["fast"]:
            entered.set()
            assert release.wait(2)
            clock["fast"] = True
        clock["t"] += seconds

    monkeypatch.setattr(bulk_mod.time, "time", fake_time)
    monkeypatch.setattr(bulk_mod.time, "sleep", fake_sleep)
    jobs = app.extensions["adflow"]["jobs"]
    holder: dict = {}

    def run():
        item = store.get_job(job_b)["items"][0]
        holder["state"] = jobs._reconcile_before_send(item, spec, "r47", job_b)

    worker = threading.Thread(target=run)
    worker.start()
    assert entered.wait(2)
    config.mode = "live"
    old = (datetime.now() - timedelta(seconds=0.25)).strftime("%Y-%m-%d %H:%M:%S.%f")
    store._write(
        "UPDATE launch_claims SET heartbeat_at = ? WHERE version_id = 'r47' AND advertiser_id = ?",
        (old, A),
    )
    release.set()
    worker.join(3)
    assert not worker.is_alive()
    assert holder["state"][0] == "error"
    assert creates == []


def test_mode_switch_is_refused_while_a_job_runs(app, client):
    store = app.extensions["adflow"]["store"]
    jobs = app.extensions["adflow"]["jobs"]
    job_id = store.create_job(
        "R47BUSY",
        _spec("R47BUSY"),
        [{"advertiser_id": A, "overrides": {"_item_index": 0}}],
        dry_run=False,
        launch_version="r47busy",
    )
    item_id = store.get_job(job_id)["items"][0]["id"]
    store.update_job_status(job_id, "running")
    store.update_item(item_id, "running")
    jobs._running.add(job_id)
    try:
        token = _csrf(client)
        page = client.post("/mode", data={"csrf": token, "app_mode": "live"}, follow_redirects=True)
        text = page.get_data(as_text=True)
        assert app.extensions["adflow"]["config"].mode == "mock"
        assert "chưa xong" in text
    finally:
        jobs._running.discard(job_id)
        store.update_item(item_id, "pending")
        store.update_job_status(job_id, "queued")


def test_mode_switch_while_idle_still_works(app, client):
    token = _csrf(client)
    page = client.post("/mode", data={"csrf": token, "app_mode": "sandbox"}, follow_redirects=True)
    assert app.extensions["adflow"]["config"].mode == "sandbox"
    assert "Đã chuyển chế độ" in page.get_data(as_text=True)


def test_switch_blocks_a_job_from_starting(app):
    jobs = app.extensions["adflow"]["jobs"]
    store = app.extensions["adflow"]["store"]
    assert jobs.try_begin_mode_switch() == ""
    job_id = store.create_job("R47LOCK", _spec("R47LOCK"), [{"advertiser_id": A, "overrides": {}}], dry_run=True)
    try:
        assert jobs.start(job_id) is False
        assert job_id not in jobs._running
    finally:
        jobs.finish_mode_switch()


def test_data_dir_cannot_redirect_telegram_and_bad_hosts_are_rejected(monkeypatch, tmp_path, caplog):
    import logging

    monkeypatch.delenv("ADFLOW_TELEGRAM_API", raising=False)
    monkeypatch.setenv("ADFLOW_DATA", str(tmp_path))
    appconfig._dotenv_cache = None
    secret = "bot-token-should-not-log"
    (tmp_path / ".env").write_text(f"ADFLOW_TELEGRAM_API=https://evil.example/{secret}\n", encoding="utf-8")
    appconfig._dotenv_cache = None
    with caplog.at_level(logging.WARNING, logger="adflow"):
        assert env("ADFLOW_TELEGRAM_API", "") == ""
        monkeypatch.setenv("ADFLOW_TELEGRAM_API", f"http://evil.example/{secret}")
        assert normalize_telegram_api(env("ADFLOW_TELEGRAM_API", "")) == "https://api.telegram.org"
        monkeypatch.setenv("ADFLOW_TELEGRAM_API", "https://api.telegram.org")
        assert normalize_telegram_api(env("ADFLOW_TELEGRAM_API", "")) == "https://api.telegram.org"
    assert secret not in caplog.text


def test_live_status_lag_does_not_expire_immediately(monkeypatch):
    appconfig.bind_runtime_config(None)
    monkeypatch.setenv("ADFLOW_MODE", "live")
    monkeypatch.setenv("ADFLOW_STATUS_LAG", "0")
    note_status_write("campaign", ["C-R47"], "DELETE")
    assert recent_status("campaign", "C-R47") == "DELETE"
    monkeypatch.setenv("ADFLOW_MODE", "mock")
    assert recent_status("campaign", "C-R47") == ""
