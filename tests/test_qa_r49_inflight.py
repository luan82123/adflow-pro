"""QA R49: thời gian chờ inflight phải đủ cả grace, không còn một nửa."""

import time
from datetime import datetime, timedelta

import builder
import bulk as bulk_mod
from bulk import _stamp_bodies
from tests.test_qa_r18 import _spec
from tests.test_qa_r25 import A
from tiktok_api import TikTokAPI


def _claim(store, job_id, stamp: datetime):
    store._write(
        "INSERT INTO launch_claims (version_id, advertiser_id, status, job_id, campaign_id, adgroup_id, ad_id, updated_at, inflight_job, heartbeat_at, late_until) "
        "VALUES ('r49', ?, 'pending', ?, '', '', '', ?, 0, '', '')",
        (A, job_id, stamp.strftime("%Y-%m-%d %H:%M:%S.%f")),
    )


def _install_clock(monkeypatch, start: datetime):
    clock = {"now": start}
    slept = []
    real = bulk_mod.datetime

    class Clock:
        @staticmethod
        def now(tz=None):
            return clock["now"]

        strptime = staticmethod(real.strptime)

    def fake_sleep(seconds):
        slept.append(seconds)
        clock["now"] += timedelta(seconds=seconds)

    monkeypatch.setattr(bulk_mod, "datetime", Clock)
    monkeypatch.setattr(bulk_mod.time, "sleep", fake_sleep)
    monkeypatch.setattr(bulk_mod.time, "monotonic", lambda: clock["now"].timestamp())
    return slept, clock


def test_live_inflight_grace_waits_the_full_floor(app, monkeypatch):
    monkeypatch.setenv("ADFLOW_INFLIGHT_GRACE", "1.0")
    config = app.extensions["adflow"]["config"]
    config.mode = "live"
    store = app.extensions["adflow"]["store"]
    spec = _spec("R49LIVE")
    job_id = store.create_job("R49LIVE", spec, [{"advertiser_id": A, "overrides": {}}], dry_run=False, launch_version="r49")
    start = datetime(2026, 1, 1, 0, 0, 0)
    _claim(store, job_id, start)
    slept, _clock = _install_clock(monkeypatch, start)
    jobs = app.extensions["adflow"]["jobs"]
    monkeypatch.setattr(jobs.runner, "adopt", lambda *args, **kwargs: {})
    item = store.get_job(job_id)["items"][0]
    claim = store.get_launch_claim("r49", A)
    jobs._wait_for_inflight(item, spec, "r49", claim, {})
    assert sum(slept) >= 7.9
    assert sum(slept) <= 8.05


def test_mock_inflight_grace_waits_in_real_time(app, monkeypatch):
    monkeypatch.setenv("ADFLOW_INFLIGHT_GRACE", "0.6")
    config = app.extensions["adflow"]["config"]
    config.mode = "mock"
    store = app.extensions["adflow"]["store"]
    spec = _spec("R49MOCK")
    job_id = store.create_job("R49MOCK", spec, [{"advertiser_id": A, "overrides": {}}], dry_run=False, launch_version="r49")
    _claim(store, job_id, datetime.now())
    jobs = app.extensions["adflow"]["jobs"]
    monkeypatch.setattr(jobs.runner, "adopt", lambda *args, **kwargs: {})
    item = store.get_job(job_id)["items"][0]
    claim = store.get_launch_claim("r49", A)
    started = time.perf_counter()
    jobs._wait_for_inflight(item, spec, "r49", claim, {})
    elapsed = time.perf_counter() - started
    assert elapsed >= 0.6 - 0.08


def test_inflight_create_is_adopted_instead_of_duplicated(app, monkeypatch):
    """Request A còn bay 6 giây. Grace hiệu lực là 8 giây. Worker B phải nhận lại, không tạo thêm."""
    monkeypatch.setenv("ADFLOW_INFLIGHT_GRACE", "1.0")
    config = app.extensions["adflow"]["config"]
    config.mode = "live"
    store = app.extensions["adflow"]["store"]
    store.set_setting("allow_live_bulk_writes", "1")
    jobs = app.extensions["adflow"]["jobs"]
    spec = _spec("R49DUP")
    job_id = store.create_job(
        "R49DUP",
        spec,
        [{"advertiser_id": A, "overrides": {"_item_index": 0}}],
        dry_run=False,
        launch_version="r49dup",
    )
    start = datetime(2026, 1, 1, 0, 0, 0)
    store._write(
        "INSERT INTO launch_claims (version_id, advertiser_id, status, job_id, campaign_id, adgroup_id, ad_id, updated_at, inflight_job, heartbeat_at, late_until) "
        "VALUES ('r49dup', ?, 'pending', ?, '', '', '', ?, 0, '', '')",
        (A, job_id, start.strftime("%Y-%m-%d %H:%M:%S.%f")),
    )
    item = store.get_job(job_id)["items"][0]
    merged = jobs.runner._name_spec(builder.merge(spec, item.get("overrides") or {}), item)
    bodies = _stamp_bodies(builder.payloads(A, merged, run_key=f"r49dup:{A}:0"), "r49dup", A, 0)
    campaign_name = bodies["campaign"]["campaign_name"]
    adgroup_name = bodies["adgroup"]["adgroup_name"]
    ad_name = bodies["ad"].get("ad_name") or (bodies["ad"].get("creatives") or [{}])[0].get("ad_name")
    assert campaign_name and adgroup_name and ad_name
    slept, clock = _install_clock(monkeypatch, start)
    creates: list[str] = []

    def landed():
        return (clock["now"] - start).total_seconds() + 1e-9 >= 6

    def campaign_get(self, advertiser_id):
        if not landed():
            return {"list": []}
        return {"list": [{
            "advertiser_id": advertiser_id,
            "campaign_id": "camp-a",
            "campaign_name": campaign_name,
            "operation_status": "ENABLE",
            "create_time": "2026-01-01 00:00:06",
        }]}

    def adgroup_get(self, advertiser_id):
        if not landed():
            return {"list": []}
        return {"list": [{
            "advertiser_id": advertiser_id,
            "campaign_id": "camp-a",
            "adgroup_id": "group-a",
            "adgroup_name": adgroup_name,
            "operation_status": "ENABLE",
            "create_time": "2026-01-01 00:00:06",
        }]}

    def ad_get(self, advertiser_id):
        if not landed():
            return {"list": []}
        return {"list": [{
            "advertiser_id": advertiser_id,
            "adgroup_id": "group-a",
            "ad_id": "ad-a",
            "ad_name": ad_name,
            "operation_status": "ENABLE",
            "create_time": "2026-01-01 00:00:06",
        }]}

    def reject_create(kind):
        def create(self, body):
            creates.append(kind)
            return {"campaign_id": "dup-c", "adgroup_id": "dup-g", "ad_id": "dup-a"}

        return create

    monkeypatch.setattr(TikTokAPI, "campaign_get", campaign_get)
    monkeypatch.setattr(TikTokAPI, "adgroup_get", adgroup_get)
    monkeypatch.setattr(TikTokAPI, "ad_get", ad_get)
    monkeypatch.setattr(TikTokAPI, "campaign_create", reject_create("campaign"))
    monkeypatch.setattr(TikTokAPI, "adgroup_create", reject_create("adgroup"))
    monkeypatch.setattr(TikTokAPI, "ad_create", reject_create("ad"))
    jobs.run_inline(job_id, confirmed=True)
    fresh = store.get_job(job_id)
    created = (fresh["items"][0].get("result") or {}).get("created") or {}
    assert creates == []
    assert sum(slept) >= 7.9
    assert fresh["items"][0]["status"] == "success"
    assert created.get("campaign_id") == "camp-a"
    assert created.get("adgroup_id") == "group-a"
    assert created.get("ad_ids") == ["ad-a"]


def test_resume_clears_a_stale_stop_all_flag(app, client):
    from tests.test_qa_r18 import _csrf

    store = app.extensions["adflow"]["store"]
    config = app.extensions["adflow"]["config"]
    store.set_setting("stop_all_active", "1")
    app.extensions["adflow"]["jobs"].resume_incomplete()
    assert store.get_setting("stop_all_active") != "1"
    page = client.post("/mode", data={"csrf": _csrf(client), "app_mode": "sandbox"}, follow_redirects=True)
    assert config.mode == "sandbox"
    assert "chưa xong" not in page.get_data(as_text=True)
