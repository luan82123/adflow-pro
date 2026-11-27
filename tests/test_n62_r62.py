"""R62: cổng tiền, trần cứng khi min > max, và scheduled_budget trên mock."""

import json

import mock_tiktok
from guard import authorize_money_write, check_spec, load_guard
from tests.test_qa_r18 import _csrf, _spec
from tiktok_api import TikTokAPI

A = "7200000000000002001"
B = "7200000000000002003"


def _draft(client, store, name, budget=1_000_000):
    spec = _spec(name)
    spec["campaign"]["budget"] = budget
    spec["campaign"]["budget_optimize_on"] = True
    store.save_wizard_draft(name, spec, name, "admin@adflow.local")
    token = _csrf(client, "/campaigns/new")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = name
        sess["csrf"] = token
    return token


def _campaigns(api):
    return api.campaign_get(A).get("list") or []


def test_run_real_retry_and_resume_recheck_guard(client, app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token(), mode="mock")
    token = _draft(client, store, "R62WARN", budget=12_000_000)
    dry = client.post(
        "/bulk",
        data={
            "csrf": token,
            "dry_run": "1",
            "enabled": [A],
            "job_name": "R62 dry",
        },
        follow_redirects=False,
    )
    dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    from tests.test_adflow import _wait_job

    _wait_job(client, dry_id)
    before = len(_campaigns(api))
    refused = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token}, follow_redirects=True)
    body = refused.get_data(as_text=True)
    detail = store.get_job(dry_id)
    assert "xác nhận lần 2" in body, [(item["advertiser_id"], item.get("overrides"), item["status"]) for item in detail["items"]]
    assert len(_campaigns(api)) == before
    for item in detail["items"]:
        overrides = dict(item.get("overrides") or {})
        overrides["budget"] = "60000000"
        store._write("UPDATE job_items SET overrides_json = ? WHERE id = ?", (json.dumps(overrides), item["id"]))
    blocked = client.post(
        f"/jobs/{dry_id}/run-real",
        data={"csrf": token, "guard_confirm": "1"},
        follow_redirects=True,
    )
    assert "chặn" in blocked.get_data(as_text=True).lower()
    assert len(_campaigns(api)) == before
    token = _draft(client, store, "R62OK")
    ok_dry = client.post("/bulk", data={"csrf": token, "dry_run": "1", "enabled": A, "job_name": "R62 ok"}, follow_redirects=False)
    ok_id = int(ok_dry.headers["Location"].rstrip("/").split("/")[-1])
    _wait_job(client, ok_id)
    allowed = client.post(f"/jobs/{ok_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    assert allowed.status_code == 302
    hits = []
    real = authorize_money_write

    def spy(verdicts, *, confirmed, store=None):
        hits.append(confirmed)
        return ""

    monkeypatch.setattr("guard.authorize_money_write", spy)
    token = _draft(client, store, "R62GATE")
    client.post("/bulk", data={"csrf": token, "action": "run", "enabled": A, "guard_confirm": "1", "job_name": "gate bulk"})
    assert hits, "POST /bulk action=run không qua cổng Guard"
    token = _draft(client, store, "R62DIRECT")
    client.post("/run-real", data={"csrf": token, "enabled": A, "guard_confirm": "1", "job_name": "gate direct"})
    assert len(hits) >= 2
    token = _draft(client, store, "R62DRY")
    gate_dry = client.post("/bulk", data={"csrf": token, "dry_run": "1", "enabled": A, "job_name": "gate dry"}, follow_redirects=False)
    gate_id = int(gate_dry.headers["Location"].rstrip("/").split("/")[-1])
    _wait_job(client, gate_id)
    client.post(f"/jobs/{gate_id}/run-real", data={"csrf": token, "guard_confirm": "1"})
    assert len(hits) >= 3
    job = store.list_jobs()[0]
    client.post(f"/jobs/{job['id']}/retry", data={"csrf": token, "guard_confirm": "1"})
    assert len(hits) >= 4
    finished = next(row for row in store.list_jobs() if not row["dry_run"])
    _wait_job(client, finished["id"])
    app.extensions["adflow"]["jobs"].resume_stuck(finished["id"], confirmed=True)
    assert len(hits) >= 5
    assert real([], confirmed=True) == ""


def test_min_above_max_still_blocks_the_ceiling(client, app):
    store = app.extensions["adflow"]["store"]
    store.set_setting(
        "budget_minimums",
        json.dumps({"campaign_daily": {"USD": 50, "GBP": 50, "EUR": 50, "VND": 60_000_000}, "adgroup_daily": {"USD": 20, "GBP": 20, "EUR": 20, "VND": 200_000}}),
    )
    store.set_setting("budget_guard", json.dumps({"max_daily": {"campaign": {"VND": 50_000_000}, "adgroup": {"VND": 50_000_000}}, "zero_factor": 5}))
    spec = _spec("CEIL")
    spec["campaign"]["budget"] = 55_000_000
    verdict = check_spec(load_guard(store), spec, {"currency": "VND"})
    assert verdict.status == "block"
    assert "trần" in verdict.reasons[0]
    token = _csrf(client, "/settings")
    before = store.get_setting("budget_minimums")
    client.post(
        "/settings",
        data={"csrf": token, "action": "minimums", "min_campaign_daily_VND": "70000000"},
        follow_redirects=True,
    )
    assert store.get_setting("budget_minimums") == before


def test_scheduled_budget_alone_updates_the_adgroup(app):
    store = app.extensions["adflow"]["store"]
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token(), mode="mock")
    camp = api.campaign_create({"advertiser_id": A, "campaign_name": "SCH", "objective_type": "TRAFFIC"})
    group = api.adgroup_create(
        {"advertiser_id": A, "campaign_id": camp["campaign_id"], "adgroup_name": "Ngay", "budget": 1_000_000, "budget_mode": "BUDGET_MODE_DAY"}
    )
    data = api.adgroup_scheduled_budget_update(A, group["adgroup_id"], 1_200_000)
    assert data.get("updated")
    assert data["updated"][0]["scheduled_budget"] == 1_200_000
    saved = next(row for row in mock_tiktok.STATE["adgroups"] if row["adgroup_id"] == group["adgroup_id"])
    assert saved["scheduled_budget"] == 1_200_000
    assert saved["budget"] == 1_000_000
