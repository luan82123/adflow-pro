"""QA R14: checkpoint không dùng chung, đối soát theo dấu, tên không vượt 512."""

import threading
import time

import pytest

import builder
import mock_tiktok
from bulk import object_marker, stamped_name
from tiktok_api import TikTokAPI

A = "7200000000000002001"
B = "7200000000000002002"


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


def _api(app, store) -> TikTokAPI:
    return TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())


def _wait(store, job_id: int) -> dict:
    deadline = time.time() + 8
    while time.time() < deadline:
        job = store.get_job(job_id)
        if job and job["status"] in ("success", "failed", "partial"):
            return job
        time.sleep(0.05)
    return store.get_job(job_id)


def _counts(app, store, account: str, name: str) -> tuple[int, int, int]:
    api = _api(app, store)
    campaigns = [row for row in (api.campaign_get(account).get("list") or []) if str(row.get("campaign_name") or "").startswith(name + " #")]
    cids = {row.get("campaign_id") for row in campaigns}
    groups = [row for row in (api.adgroup_get(account).get("list") or []) if row.get("campaign_id") in cids]
    gids = {row.get("adgroup_id") for row in groups}
    ads = [row for row in (api.ad_get(account).get("list") or []) if row.get("adgroup_id") in gids]
    return len(campaigns), len(groups), len(ads)


def test_parallel_real_jobs_do_not_swap_ids(app, monkeypatch):
    monkeypatch.setenv("ADFLOW_MOCK_DEDUPE", "0")
    monkeypatch.setenv("ADFLOW_MOCK_SLOW_SECONDS", "0.4")
    store = app.extensions["adflow"]["store"]
    barrier = threading.Barrier(2)
    job_ids: list[int] = []
    errors: list[Exception] = []

    def launch(account: str, name: str) -> None:
        local = app.test_client()
        try:
            token = _csrf(local)
            store.save_wizard_draft(name, _spec(name), name, "admin@adflow.local")
            with local.session_transaction() as sess:
                sess["wizard_draft_id"] = name
                sess["csrf"] = token
            dry = local.post("/bulk", data={"csrf": token, "enabled": account, "dry_run": "1"}, follow_redirects=False)
            dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
            _wait(store, dry_id)
            barrier.wait(5)
            real = local.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
            job_ids.append(int(real.headers["Location"].rstrip("/").split("/")[-1]))
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=launch, args=(account, name)) for account, name in ((A, "R14A-SLOWB"), (B, "R14B-SLOWB"))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(12)
    assert not errors
    for job_id in job_ids:
        assert _wait(store, job_id)["status"] == "success"
    claims = []
    for account, name in ((A, "R14A-SLOWB"), (B, "R14B-SLOWB")):
        assert _counts(app, store, account, name) == (1, 1, 1)
        claim = store.get_launch_claim(name, account)
        assert claim["status"] == "created"
        claims.append(claim)
        job = next(store.get_job(job_id) for job_id in job_ids if store.get_setting(f"job_version:{job_id}") == name)
        assert all(item["status"] == "success" for item in job["items"])
    assert claims[0]["ad_id"] != claims[1]["ad_id"]
    assert claims[0]["adgroup_id"] != claims[1]["adgroup_id"]
    assert claims[0]["campaign_id"] != claims[1]["campaign_id"]


def test_old_and_unreadable_create_time(app, monkeypatch):
    monkeypatch.setenv("ADFLOW_MOCK_DEDUPE", "0")
    store = app.extensions["adflow"]["store"]
    name = "R14OLD"
    version = f"d{name}"
    marked = stamped_name(name, object_marker(version, A, 0, "campaign"))
    seeded = _api(app, store).campaign_create({"advertiser_id": A, "campaign_name": marked, "objective_type": "TRAFFIC", "request_id": "old-1"})
    with mock_tiktok._lock:
        for row in mock_tiktok.STATE["campaigns"]:
            if row.get("campaign_name") == marked:
                row["create_time"] = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() - 25 * 3600))
    job_id = store.create_job(name, _spec(name), [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version=version)
    store._write(
        "INSERT INTO launch_claims (version_id, advertiser_id, status, job_id, campaign_id, updated_at) VALUES (?,?, 'pending', ?, '', ?)",
        (version, A, job_id, "2026-11-19 00:00:00"),
    )
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    assert store.get_job(job_id)["items"][0]["result"]["created"]["campaign_id"] == str(seeded["campaign_id"])
    assert _counts(app, store, A, name) == (1, 1, 1)

    bad = "R14BAD"
    bad_version = f"d{bad}"
    bad_name = stamped_name(bad, object_marker(bad_version, A, 0, "campaign"))
    _api(app, store).campaign_create({"advertiser_id": A, "campaign_name": bad_name, "objective_type": "TRAFFIC", "request_id": "bad-1"})
    with mock_tiktok._lock:
        for row in mock_tiktok.STATE["campaigns"]:
            if row.get("campaign_name") == bad_name:
                row["create_time"] = "2026-11-19T00:00:00Z"
    bad_job = store.create_job(bad, _spec(bad), [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version=bad_version)
    store._write(
        "INSERT INTO launch_claims (version_id, advertiser_id, status, job_id, campaign_id, updated_at) VALUES (?,?, 'unknown', ?, '', ?)",
        (bad_version, A, bad_job, "2026-11-19 00:00:00"),
    )
    app.extensions["adflow"]["jobs"].run_inline(bad_job, confirmed=True)
    failed = store.get_job(bad_job)
    assert failed["status"] == "failed"
    assert "create_time" in (failed["items"][0]["error"] or "")
    assert _counts(app, store, A, bad) == (1, 0, 0)


def test_fresh_pending_waits_before_creating_again(app, monkeypatch):
    monkeypatch.setenv("ADFLOW_MOCK_DEDUPE", "0")
    monkeypatch.setenv("ADFLOW_INFLIGHT_GRACE", "2")
    store = app.extensions["adflow"]["store"]
    name = "R14FLY"
    version = f"d{name}"
    marked = stamped_name(name, object_marker(version, A, 0, "campaign"))
    seeded = _api(app, store).campaign_create({"advertiser_id": A, "campaign_name": marked, "objective_type": "TRAFFIC", "request_id": "fly-1"})
    seen = {"n": 0}
    original = TikTokAPI.campaign_get

    def hide_first(self, advertiser_id: str):
        seen["n"] += 1
        data = original(self, advertiser_id)
        if seen["n"] == 1:
            data = dict(data)
            data["list"] = [row for row in data.get("list") or [] if row.get("campaign_name") != marked]
        return data

    monkeypatch.setattr(TikTokAPI, "campaign_get", hide_first)
    job_id = store.create_job(name, _spec(name), [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version=version)
    store._write(
        "INSERT INTO launch_claims (version_id, advertiser_id, status, job_id, campaign_id, updated_at) VALUES (?,?, 'pending', ?, '', ?)",
        (version, A, job_id, time.strftime("%Y-%m-%d %H:%M:%S")),
    )
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    job = store.get_job(job_id)
    assert job["status"] == "success"
    assert job["items"][0]["result"]["created"]["campaign_id"] == str(seeded["campaign_id"])
    assert _counts(app, store, A, name) == (1, 1, 1)
    assert seen["n"] >= 2


def test_duplicate_marker_can_be_resolved_by_admin(client, app, monkeypatch):
    monkeypatch.setenv("ADFLOW_MOCK_DEDUPE", "0")
    store = app.extensions["adflow"]["store"]
    name = "R14DUP"
    token = _csrf(client)
    store.save_wizard_draft(name, _spec(name), name, "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = name
        sess["csrf"] = token
    dry = client.post("/bulk", data={"csrf": token, "enabled": A, "dry_run": "1"}, follow_redirects=False)
    dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, dry_id)["status"] == "success"
    marked = stamped_name(name, object_marker(name, A, 0, "campaign"))
    api = _api(app, store)
    first = api.campaign_create({"advertiser_id": A, "campaign_name": marked, "objective_type": "TRAFFIC", "request_id": "d1"})
    second = api.campaign_create({"advertiser_id": A, "campaign_name": marked, "objective_type": "TRAFFIC", "request_id": "d2"})
    with mock_tiktok._lock:
        for row in mock_tiktok.STATE["campaigns"]:
            if row.get("campaign_id") == second["campaign_id"]:
                row["operation_status"] = "DELETE"
    kept = api.campaign_create({"advertiser_id": A, "campaign_name": marked, "objective_type": "TRAFFIC", "request_id": "d3"})
    job_id = store.create_job(name, _spec(name), [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version=name)
    store._write(
        "INSERT INTO launch_claims (version_id, advertiser_id, status, job_id, campaign_id, updated_at) VALUES (?,?, 'unknown', ?, '', ?)",
        (name, A, job_id, "2026-11-19 00:00:00"),
    )
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    job = store.get_job(job_id)
    assert "trùng dấu" in (job["items"][0]["error"] or "")
    assert first["campaign_id"] in job["items"][0]["error"]
    assert kept["campaign_id"] in job["items"][0]["error"]
    assert second["campaign_id"] not in job["items"][0]["error"]
    assert "Hãy thử lại sau" not in job["items"][0]["error"]
    page = client.get(f"/jobs/{dry_id}").get_data(as_text=True)
    assert "TK chưa có" not in page
    real = client.get(f"/jobs/{job_id}").get_data(as_text=True)
    assert "Ghi nhận ID đã đối soát" in real
    client.post(
        f"/jobs/{job_id}/resolve",
        data={"csrf": token, "advertiser_id": A, "campaign_id": kept["campaign_id"]},
    )
    client.post(f"/jobs/{job_id}/retry", data={"csrf": token, "guard_confirm": "1"})
    assert _wait(store, job_id)["status"] == "success"
    assert _counts(app, store, A, name) == (3, 1, 1)
    groups = api.adgroup_get(A).get("list") or []
    assert any(row.get("campaign_id") == kept["campaign_id"] for row in groups)
    assert not any(row.get("campaign_id") == first["campaign_id"] for row in groups)


def test_names_are_cut_to_fit_the_marker_and_dry_run_shows_it(client, app):
    too_long = "L" * 503
    assert any("502" in item for item in builder.validate(_spec(too_long)))
    assert any("502" in item for item in builder.validate(_spec("漢" * 252)))
    assert builder.validate(_spec("漢" * 251)) == [] or not any("502" in item for item in builder.validate(_spec("漢" * 251)))
    stamped = stamped_name("A" * 600, "abcd1234")
    assert stamped.endswith(" #abcd1234")
    assert builder.name_weight(stamped) <= 512
    store = app.extensions["adflow"]["store"]
    token = _csrf(client)
    store.save_wizard_draft("long", _spec(too_long), "long", "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = "long"
        sess["csrf"] = token
    dry = client.post("/bulk", data={"csrf": token, "enabled": A, "dry_run": "1"}, follow_redirects=False)
    dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    failed = _wait(store, dry_id)
    assert failed["status"] == "failed"
    assert "502" in (failed["items"][0]["error"] or "")
    assert _counts(app, store, A, too_long) == (0, 0, 0)
    token = _csrf(client)
    store.save_wizard_draft("short", _spec("R14ok"), "short", "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = "short"
        sess["csrf"] = token
    checked = client.post("/bulk", data={"csrf": token, "enabled": A, "dry_run": "1"}, follow_redirects=False)
    checked_id = int(checked.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, checked_id)["status"] == "success"
    payload = client.get(f"/api/jobs/{checked_id}").get_json()
    assert payload["items"][0]["campaign_name"].startswith("R14ok #")
    assert payload["items"][0]["error_vi"].startswith("Tên gửi TikTok:")
