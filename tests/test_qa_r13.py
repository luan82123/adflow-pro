"""QA R13: đối soát đúng dấu, đúng giờ TikTok, và chạy tiếp level còn thiếu khi mock không dedupe."""

import time
from datetime import datetime, timezone

import pytest

import builder
from bulk import ReconcileError, _created_timestamp, _pick, object_marker, stamped_name
from tiktok_api import TikTokAPI

ACCOUNT = "7200000000000002001"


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


def _settle(store) -> None:
    for job in store.list_jobs():
        if job["status"] not in ("success", "failed", "partial"):
            _wait(store, job["id"])


def _marked(stored, name: str) -> bool:
    return str(stored or "").startswith(name + " #")


def _counts(app, store, account: str, name: str) -> tuple[int, int, int]:
    api = _api(app, store)
    campaigns = [row for row in (api.campaign_get(account).get("list") or []) if _marked(row.get("campaign_name"), name)]
    cids = {row.get("campaign_id") for row in campaigns}
    groups = [row for row in (api.adgroup_get(account).get("list") or []) if row.get("campaign_id") in cids]
    gids = {row.get("adgroup_id") for row in groups}
    ads = [row for row in (api.ad_get(account).get("list") or []) if row.get("adgroup_id") in gids]
    return len(campaigns), len(groups), len(ads)


def _launch(client, app, draft_id: str, spec: dict):
    store = app.extensions["adflow"]["store"]
    token = _csrf(client)
    store.save_wizard_draft(draft_id, spec, draft_id, "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = draft_id
        sess["csrf"] = token
    dry = client.post("/bulk", data={"csrf": token, "enabled": ACCOUNT, "dry_run": "1"}, follow_redirects=False)
    dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, dry_id)["status"] == "success"
    first = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    first_id = int(first.headers["Location"].rstrip("/").split("/")[-1])
    return store, token, dry_id, first_id


@pytest.fixture
def dedupe_mode(monkeypatch, request):
    monkeypatch.setenv("ADFLOW_MOCK_DEDUPE", request.param)
    return request.param


def test_create_time_parses_tiktok_datetime_and_epoch():
    assert _created_timestamp("2026-11-19 21:26:07") == datetime(2026, 11, 19, 21, 26, 7, tzinfo=timezone.utc).timestamp()
    assert _created_timestamp(1_700_000_000) == 1_700_000_000
    assert _created_timestamp("1700000000") == 1_700_000_000
    old = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() - 25 * 3600))
    assert _pick([{"campaign_name": "A #abc", "create_time": old, "campaign_id": "C1"}], "campaign_name", "A #abc", "")["campaign_id"] == "C1"
    with pytest.raises(ReconcileError):
        _pick([{"campaign_name": "A #abc", "create_time": "2026-11-19T00:00:00Z", "campaign_id": "C2"}], "campaign_name", "A #abc", "")


def test_marker_is_unique_per_version_account_index_and_level():
    first = object_marker("v1", ACCOUNT, 0, "campaign")
    assert first != object_marker("v2", ACCOUNT, 0, "campaign")
    assert first != object_marker("v1", ACCOUNT, 1, "campaign")
    assert first != object_marker("v1", ACCOUNT, 0, "adgroup")
    assert first != object_marker("v1", "7200000000000002002", 0, "campaign")
    assert stamped_name("Ten", first).endswith(" #" + first)


@pytest.mark.parametrize("dedupe_mode", ["1", "0"], indirect=True)
@pytest.mark.parametrize("level", ["campaign", "adgroup", "ad"])
def test_lost_response_then_every_path_stays_at_one(client, app, dedupe_mode, level):
    name = f"R13{level[:2]}{dedupe_mode}"
    spec = _spec(name)
    if level == "campaign":
        spec["campaign"]["campaign_name"] = name + "TMO"
        label = name + "TMO"
    elif level == "adgroup":
        spec["adgroup"]["adgroup_name"] = "GTMO"
        label = name
    else:
        spec["ad"]["ad_name"] = "DTMO"
        label = name
    store, token, dry_id, first_id = _launch(client, app, f"d{name}", spec)
    _wait(store, first_id)
    assert _counts(app, store, ACCOUNT, label)[0] <= 1
    client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    _settle(store)
    assert _counts(app, store, ACCOUNT, label)[0] <= 1
    client.post(f"/jobs/{first_id}/retry", data={"csrf": token, "guard_confirm": "1"})
    _settle(store)
    version = store.get_setting(f"job_version:{first_id}")
    store._write("UPDATE launch_claims SET status = 'pending' WHERE version_id = ? AND advertiser_id = ?", (version, ACCOUNT))
    store._write("UPDATE jobs SET status = 'running' WHERE id = ?", (first_id,))
    store._write("UPDATE job_items SET status = 'running' WHERE job_id = ?", (first_id,))
    app.extensions["adflow"]["jobs"].resume_incomplete()
    _wait(store, first_id)
    assert _counts(app, store, ACCOUNT, label) == (1, 1, 1)
    sample = next(row for row in _api(app, store).campaign_get(ACCOUNT).get("list") or [] if _marked(row.get("campaign_name"), label))
    assert isinstance(sample["create_time"], str)
    assert len(sample["create_time"]) == 19


@pytest.mark.parametrize("dedupe_mode", ["1", "0"], indirect=True)
def test_adgroup_rejection_can_be_retried_and_followed_up(client, app, dedupe_mode):
    name = f"R13AG4{dedupe_mode}"
    spec = _spec(name)
    spec["adgroup"]["adgroup_name"] = name + "FAIL"
    store, token, dry_id, first_id = _launch(client, app, f"d{name}", spec)
    first = _wait(store, first_id)
    assert first["status"] == "failed"
    assert _counts(app, store, ACCOUNT, name) == (1, 0, 0)
    claim = store.get_launch_claim(store.get_setting(f"job_version:{first_id}"), ACCOUNT)
    assert claim["status"] == "partial"
    assert "chưa có chiến dịch" in client.get(f"/jobs/{dry_id}").get_data(as_text=True)
    follow = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    _settle(store)
    assert "Không còn tài khoản chưa có chiến dịch" not in follow.get_data(as_text=True)
    assert "đã có chiến dịch ở lượt khác" not in follow.get_data(as_text=True)
    assert _counts(app, store, ACCOUNT, name) == (1, 1, 1)

    name = f"R13AG4b{dedupe_mode}"
    spec = _spec(name)
    spec["adgroup"]["adgroup_name"] = name + "FAIL"
    store, token, dry_id, first_id = _launch(client, app, f"d{name}", spec)
    assert _wait(store, first_id)["status"] == "failed"
    client.post(f"/jobs/{first_id}/retry", data={"csrf": token, "guard_confirm": "1"})
    retried = _wait(store, first_id)
    assert retried["status"] == "success"
    assert "đã có chiến dịch ở lượt khác" not in (retried["items"][0]["error"] or "")
    assert _counts(app, store, ACCOUNT, name) == (1, 1, 1)


@pytest.mark.parametrize("dedupe_mode", ["1", "0"], indirect=True)
def test_reconcile_error_does_not_create_another_object(client, app, dedupe_mode, monkeypatch):
    monkeypatch.setenv("ADFLOW_MOCK_GET_FAULT", "campaign")
    name = f"R13GET{dedupe_mode}TMO"
    store, token, dry_id, first_id = _launch(client, app, f"d{name}", _spec(name))
    job = _wait(store, first_id)
    assert "Chưa tạo thêm" in (job["items"][0]["error"] or "")
    assert store.get_launch_claim(store.get_setting(f"job_version:{first_id}"), ACCOUNT)["status"] == "unknown"
    monkeypatch.delenv("ADFLOW_MOCK_GET_FAULT", raising=False)
    assert _counts(app, store, ACCOUNT, name) == (1, 0, 0)
    client.post(f"/jobs/{first_id}/retry", data={"csrf": token, "guard_confirm": "1"})
    assert _wait(store, first_id)["status"] == "success"
    assert _counts(app, store, ACCOUNT, name) == (1, 1, 1)


@pytest.mark.parametrize("dedupe_mode", ["1", "0"], indirect=True)
def test_resume_of_pending_claim_adopts_instead_of_creating(client, app, dedupe_mode):
    store = app.extensions["adflow"]["store"]
    name = f"R13PEND{dedupe_mode}"
    version = f"d{name}"
    spec = _spec(name)
    marked = stamped_name(name, object_marker(version, ACCOUNT, 0, "campaign"))
    seeded = _api(app, store).campaign_create({"advertiser_id": ACCOUNT, "campaign_name": marked, "objective_type": "TRAFFIC", "request_id": f"seed-{name}"})
    job_id = store.create_job(name, spec, [{"advertiser_id": ACCOUNT, "overrides": {"_item_index": 0}}], dry_run=False, launch_version=version)
    store._write(
        "INSERT INTO launch_claims (version_id, advertiser_id, status, job_id, campaign_id, updated_at) VALUES (?,?, 'pending', ?, '', ?)",
        (version, ACCOUNT, job_id, "2026-11-19 00:00:00"),
    )
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    job = store.get_job(job_id)
    assert job["status"] == "success"
    assert job["items"][0]["result"]["created"]["campaign_id"] == str(seeded["campaign_id"])
    assert _counts(app, store, ACCOUNT, name) == (1, 1, 1)


@pytest.mark.parametrize("dedupe_mode", ["1", "0"], indirect=True)
def test_reconcile_ignores_hand_made_and_other_versions(client, app, dedupe_mode):
    store = app.extensions["adflow"]["store"]
    base = f"R13SAME{dedupe_mode}"
    hand = _api(app, store).campaign_create({"advertiser_id": ACCOUNT, "campaign_name": base, "objective_type": "TRAFFIC", "request_id": f"hand-{base}"})
    spec = _spec(base)
    store1, token, dry_id, first_id = _launch(client, app, f"v1{base}", spec)
    assert _wait(store1, first_id)["status"] == "success"
    assert _counts(app, store, ACCOUNT, base) == (1, 1, 1)
    groups = _api(app, store).adgroup_get(ACCOUNT).get("list") or []
    assert not any(row.get("campaign_id") == hand["campaign_id"] for row in groups)
    store2, token2, dry2, second_id = _launch(client, app, f"v2{base}", spec)
    second = _wait(store2, second_id)
    assert second["status"] == "success"
    assert second["items"][0]["result"]["created"]["campaign_id"] != store1.get_job(first_id)["items"][0]["result"]["created"]["campaign_id"]
    assert _counts(app, store, ACCOUNT, base) == (2, 2, 2)


@pytest.mark.parametrize("dedupe_mode", ["1", "0"], indirect=True)
def test_duplicate_marker_fails_closed(client, app, dedupe_mode):
    store = app.extensions["adflow"]["store"]
    name = f"R13DUP{dedupe_mode}"
    version = f"d{name}"
    marked = stamped_name(name, object_marker(version, ACCOUNT, 0, "campaign"))
    api = _api(app, store)
    api.campaign_create({"advertiser_id": ACCOUNT, "campaign_name": marked, "objective_type": "TRAFFIC", "request_id": f"a-{name}"})
    api.campaign_create({"advertiser_id": ACCOUNT, "campaign_name": marked, "objective_type": "TRAFFIC", "request_id": f"b-{name}"})
    job_id = store.create_job(name, _spec(name), [{"advertiser_id": ACCOUNT, "overrides": {"_item_index": 0}}], dry_run=False, launch_version=version)
    store._write(
        "INSERT INTO launch_claims (version_id, advertiser_id, status, job_id, campaign_id, updated_at) VALUES (?,?, 'unknown', ?, '', ?)",
        (version, ACCOUNT, job_id, "2026-11-19 00:00:00"),
    )
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    job = store.get_job(job_id)
    assert job["status"] == "failed"
    assert "trùng dấu" in (job["items"][0]["error"] or "")
    assert "Hãy thử lại sau" not in (job["items"][0]["error"] or "")
    assert _counts(app, store, ACCOUNT, name) == (2, 0, 0)
    assert store.get_launch_claim(version, ACCOUNT)["status"] == "conflict"
