"""QA R48: mọi chỗ đọc chế độ đều theo cùng một hàm, kể cả sau khi chuyển nóng."""

import threading
import time
from datetime import datetime, timedelta

import app as app_module
import appconfig
import bulk as bulk_mod
from appconfig import load_config
from tests.test_qa_r18 import _csrf, _spec
from tests.test_qa_r25 import A
from tiktok_api import TikTokAPI, _status_lag


def _quiet(monkeypatch, tmp_path):
    monkeypatch.delenv("ADFLOW_MODE", raising=False)
    monkeypatch.delenv("ADFLOW_API_BASE", raising=False)
    monkeypatch.delenv("ADFLOW_AUTH_BASE", raising=False)
    monkeypatch.setenv("ADFLOW_DATA", str(tmp_path))
    monkeypatch.setenv("ADFLOW_DB", str(tmp_path / "adflow.db"))
    monkeypatch.setenv("ADFLOW_STATUS_LAG", "0")
    monkeypatch.setenv("ADFLOW_OPEN_MOCK", "0")
    monkeypatch.setenv("ADFLOW_ADMIN_PASSWORD", "LivePass@123")
    monkeypatch.setattr(app_module, "_start_scheduler", lambda app: None)
    monkeypatch.setattr("flask.Flask.run", lambda *args, **kwargs: None)
    appconfig._dotenv_cache = None
    appconfig.bind_runtime_config(None)


def _seed_preferred(mode: str):
    first = app_module.create_app(load_config(), start_scheduler=False)
    first.extensions["adflow"]["store"].set_setting("preferred_mode", mode)
    appconfig.bind_runtime_config(None)
    return first


def test_main_uses_preferred_live_for_status_lag(monkeypatch, tmp_path):
    _quiet(monkeypatch, tmp_path)
    _seed_preferred("live")
    app_module.main([])
    assert appconfig.effective_mode() == "live"
    assert _status_lag() == 60.0


def test_create_app_uses_preferred_sandbox_and_env_still_wins(monkeypatch, tmp_path):
    _quiet(monkeypatch, tmp_path)
    _seed_preferred("sandbox")
    app = app_module.create_app(load_config(), start_scheduler=False)
    assert app.extensions["adflow"]["config"].mode == "sandbox"
    assert appconfig.effective_mode() == "sandbox"
    assert _status_lag() == 60.0
    monkeypatch.setenv("ADFLOW_MODE", "live")
    # Biến môi trường thắng preferred khi khởi động lại.
    appconfig.bind_runtime_config(None)
    again = app_module.create_app(load_config(), start_scheduler=False)
    assert again.extensions["adflow"]["config"].mode == "live"
    assert _status_lag() == 60.0


def test_exe_env_status_lag_zero_still_floors_when_preferred_is_live(monkeypatch, tmp_path):
    _quiet(monkeypatch, tmp_path)
    _seed_preferred("live")
    exe = tmp_path / "dist" / "AdFlowPro.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    monkeypatch.setattr(__import__("sys"), "frozen", True, raising=False)
    monkeypatch.setattr(__import__("sys"), "executable", str(exe))
    monkeypatch.delenv("ADFLOW_STATUS_LAG", raising=False)
    (exe.parent / ".env").write_text("ADFLOW_STATUS_LAG=0\n", encoding="utf-8")
    appconfig._dotenv_cache = None
    appconfig.bind_runtime_config(None)
    app = app_module.create_app(load_config(), start_scheduler=False)
    assert app.extensions["adflow"]["config"].mode == "live"
    assert _status_lag() == 60.0


def test_inflight_wait_rereads_grace_after_a_hot_switch(app, monkeypatch):
    monkeypatch.setenv("ADFLOW_INFLIGHT_GRACE", "0.2")
    store = app.extensions["adflow"]["store"]
    config = app.extensions["adflow"]["config"]
    config.mode = "mock"
    spec = _spec("R48GRACE")
    job_id = store.create_job("R48GRACE", spec, [{"advertiser_id": A, "overrides": {}}], dry_run=False, launch_version="r48g")
    origin = datetime.now()
    now = origin.strftime("%Y-%m-%d %H:%M:%S.%f")
    store._write(
        "INSERT INTO launch_claims (version_id, advertiser_id, status, job_id, campaign_id, adgroup_id, ad_id, updated_at, inflight_job, heartbeat_at, late_until) "
        "VALUES ('r48g', ?, 'pending', ?, '', '', '', ?, 0, '', '')",
        (A, job_id, now),
    )
    entered = threading.Event()
    release = threading.Event()
    clock = {"fast": False, "now": origin}
    slept = []
    real_datetime = bulk_mod.datetime

    class Clock:
        @staticmethod
        def now(tz=None):
            return clock["now"]

        strptime = staticmethod(real_datetime.strptime)

    def fake_sleep(seconds):
        slept.append(seconds)
        clock["now"] += timedelta(seconds=seconds)
        if not clock["fast"]:
            entered.set()
            assert release.wait(2)
            clock["fast"] = True

    monkeypatch.setattr(bulk_mod, "datetime", Clock)
    monkeypatch.setattr(bulk_mod.time, "sleep", fake_sleep)
    monkeypatch.setattr(bulk_mod.time, "monotonic", lambda: clock["now"].timestamp())
    jobs = app.extensions["adflow"]["jobs"]
    monkeypatch.setattr(jobs.runner, "adopt", lambda *args, **kwargs: {})
    item = store.get_job(job_id)["items"][0]
    claim = store.get_launch_claim("r48g", A)
    holder = {}

    def run():
        holder["done"] = jobs._wait_for_inflight(item, spec, "r48g", claim, {})

    worker = threading.Thread(target=run)
    worker.start()
    assert entered.wait(2)
    config.mode = "live"
    release.set()
    worker.join(3)
    assert not worker.is_alive()
    assert sum(slept) >= 7.0


def test_reconcile_late_skips_while_a_mode_switch_is_in_progress(app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    jobs = app.extensions["adflow"]["jobs"]
    store.schedule_late_reconcile("r48", A, 1, 0, "manual", {"mode": "", "campaign": {}, "adgroup": {}, "ad": {}}, {}, False, 60)
    store._write("UPDATE late_reconcile SET next_at = '' WHERE version_id = 'r48'")
    called = []
    monkeypatch.setattr(jobs, "_reconcile_one", lambda *args, **kwargs: called.append(1) or (False, False))
    jobs._switching = True
    try:
        jobs.reconcile_late()
    finally:
        jobs._switching = False
    assert called == []


def test_queued_job_armed_late_row_and_stop_all_block_the_switch(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]
    config = app.extensions["adflow"]["config"]
    token = _csrf(client)
    store.create_job("R48Q", _spec("R48Q"), [{"advertiser_id": A, "overrides": {}}], dry_run=True)
    page = client.post("/mode", data={"csrf": token, "app_mode": "sandbox"}, follow_redirects=True)
    assert config.mode == "mock"
    assert "chưa xong" in page.get_data(as_text=True)
    store._write("UPDATE jobs SET status = 'success'")
    store.schedule_late_reconcile("r48arm", A, 1, 0, "manual", {"mode": "", "campaign": {}, "adgroup": {}, "ad": {}}, {}, True, 3600)
    store._write("UPDATE late_reconcile SET next_at = '2099-01-01 00:00:00' WHERE version_id = 'r48arm'")
    page = client.post("/mode", data={"csrf": token, "app_mode": "sandbox"}, follow_redirects=True)
    assert config.mode == "mock"
    assert "chưa xong" in page.get_data(as_text=True)
    store._write("UPDATE late_reconcile SET arm_enable = 0")
    started = threading.Event()
    release = threading.Event()

    def rows(api, advertiser_id):
        started.set()
        assert release.wait(3)
        return []

    monkeypatch.setattr(app_module, "_campaign_rows", rows)
    from app import _stop_all

    if not store.list_accounts():
        store.replace_accounts([{"advertiser_id": A, "name": "A"}])
    thread = threading.Thread(target=_stop_all, args=(lambda: TikTokAPI("http://127.0.0.1:9"), store))
    thread.start()
    try:
        assert started.wait(3)
        page = client.post("/mode", data={"csrf": token, "app_mode": "sandbox"}, follow_redirects=True)
        assert config.mode == "mock"
        assert "chưa xong" in page.get_data(as_text=True)
    finally:
        release.set()
        thread.join(3)


def test_failed_thread_start_does_not_leave_the_job_running(app, monkeypatch):
    jobs = app.extensions["adflow"]["jobs"]
    store = app.extensions["adflow"]["store"]
    job_id = store.create_job("R48THR", _spec("R48THR"), [{"advertiser_id": A, "overrides": {}}], dry_run=True)

    def boom(self):
        raise RuntimeError("không tạo được thread")

    monkeypatch.setattr(threading.Thread, "start", boom)
    try:
        jobs.start(job_id)
    except RuntimeError:
        pass
    assert job_id not in jobs._running


def test_save_config_refuses_a_busy_mode_change(app, client):
    store = app.extensions["adflow"]["store"]
    config = app.extensions["adflow"]["config"]
    job_id = store.create_job("R48SAVE", _spec("R48SAVE"), [{"advertiser_id": A, "overrides": {}}], dry_run=True)
    store.update_job_status(job_id, "running")
    token = _csrf(client)
    page = client.post(
        "/settings",
        data={"csrf": token, "action": "save", "mode": "live", "app_id": "mock-app"},
        follow_redirects=True,
    )
    assert config.mode == "mock"
    text = page.get_data(as_text=True)
    assert "chưa xong" in text
    assert "Đã lưu cấu hình" not in text
