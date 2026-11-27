"""N-65: warn chưa xác nhận không được gửi, và mỗi chunk bulk-edit đọc lại công tắc."""

import bulkedit
from appconfig import bind_runtime_config
from writeplan import prepare

A = "7200000000000002001"


def _warn_job(app):
    store = app.extensions["adflow"]["store"]
    jobs = app.extensions["adflow"]["jobs"]
    spec = {
        "campaign": {
            "budget_optimize_on": True,
            "budget": 200_000,
            "budget_mode": "BUDGET_MODE_DAY",
            "campaign_name": "N65",
            "operation_status": "DISABLE",
        },
        "adgroup": {},
        "ad": {},
    }
    items = [{"advertiser_id": A, "overrides": {"budget": "200000", "_item_index": 0}}]
    job_id = store.create_job("N65", spec, items, False)
    return store, jobs, spec, items, job_id


def _spy(jobs):
    sent = []
    jobs.runner.call = lambda *args, **kwargs: sent.append("send") or {"ok": True, "created": {}}
    return sent


def test_run_job_sends_nothing_for_an_unconfirmed_warn(app):
    store, jobs, _spec, _items, job_id = _warn_job(app)
    sent = _spy(jobs)
    jobs._run_job(job_id)
    item = store.get_job(job_id)["items"][0]
    assert sent == []
    assert item["status"] == "failed"
    assert "xác nhận lần 2" in (item.get("error") or "").lower()


def test_run_job_sends_a_warn_when_the_stored_confirmation_matches(app):
    store, jobs, spec, items, job_id = _warn_job(app)
    jobs._remember_guard(job_id, spec, items)
    sent = _spy(jobs)
    jobs._run_job(job_id)
    assert sent == ["send"]
    assert "xác nhận lần 2" not in (store.get_job(job_id)["items"][0].get("error") or "").lower()


def test_live_switch_on_still_refuses_an_unconfirmed_warn(app):
    store, jobs, _spec, _items, job_id = _warn_job(app)
    app.extensions["adflow"]["config"].mode = "live"
    store.set_setting("allow_live_bulk_writes", "1")
    bind_runtime_config(app.extensions["adflow"]["config"])
    sent = _spy(jobs)
    jobs._run_job(job_id)
    item = store.get_job(job_id)["items"][0]
    assert sent == []
    assert item["status"] == "failed"
    assert "xác nhận lần 2" in (item.get("error") or "").lower()


class _BudgetApi:
    def __init__(self, rows, level):
        self.rows = rows
        self.level = level
        self.chunks = []

    def campaign_get(self, advertiser_id):
        return {"list": self.rows}

    def adgroup_get(self, advertiser_id):
        return {"list": self.rows}

    def campaign_update(self, advertiser_id, object_id, budget):
        self.chunks.append([str(object_id)])
        return {}

    def adgroup_budgets_update(self, advertiser_id, mode, updates):
        self.chunks.append([str(row["adgroup_id"]) for row in updates])
        return {}


def _flip_off(store):
    def pause():
        store.set_setting("allow_live_bulk_writes", "0")

    return pause


def _live(app):
    store = app.extensions["adflow"]["store"]
    app.extensions["adflow"]["config"].mode = "live"
    store.set_setting("allow_live_bulk_writes", "1")
    bind_runtime_config(app.extensions["adflow"]["config"])
    return store


def test_same_advertiser_budget_chunks_stop_when_the_switch_flips(app, monkeypatch):
    store = _live(app)
    rows = [
        {"advertiser_id": A, "level": "campaign", "object_id": "CAM1000", "field": "budget", "old": 1_000_000, "new": 1_200_000, "currency": "VND", "budget_mode": "BUDGET_MODE_DAY"},
        {"advertiser_id": A, "level": "campaign", "object_id": "CAM1002", "field": "budget", "old": 1_000_000, "new": 1_200_000, "currency": "VND", "budget_mode": "BUDGET_MODE_DAY"},
    ]
    plan = prepare(store, "bulk_edit", rows, "admin@adflow.local")
    api = _BudgetApi(
        [
            {"campaign_id": "CAM1000", "budget": 1_000_000, "budget_mode": "BUDGET_MODE_DAY"},
            {"campaign_id": "CAM1002", "budget": 1_000_000, "budget_mode": "BUDGET_MODE_DAY"},
        ],
        "campaign",
    )
    monkeypatch.setattr(bulkedit, "pause_between_batches", _flip_off(store))
    kind, _base, status = bulkedit.execute_plan(
        store, api, {"plan_id": plan["plan_id"], "digest": plan["digest"]}, "admin@adflow.local"
    )
    assert status == 302
    assert api.chunks == [["CAM1000"]]
    view, code = bulkedit.result_context(store, plan["plan_id"])
    assert code == 200
    blocked = [row for row in view["result"]["rows"] if row["object_id"] == "CAM1002"]
    assert blocked[0]["outcome"] == "blocked"
    assert "khoá ghi thật" in blocked[0]["reason"].lower()
    assert "TikTok từ chối" not in blocked[0]["reason"]
    assert not blocked[0]["tiktok_message"].startswith("TikTok")


def test_adgroup_chunk_past_twenty_stops_when_the_switch_flips(app, monkeypatch):
    store = _live(app)
    rows = []
    live = []
    for index in range(21):
        object_id = f"G{index}"
        rows.append(
            {
                "advertiser_id": A,
                "level": "adgroup",
                "object_id": object_id,
                "field": "budget",
                "old": 1_000_000,
                "new": 1_200_000,
                "currency": "VND",
                "budget_mode": "BUDGET_MODE_DAY",
            }
        )
        live.append({"adgroup_id": object_id, "budget": 1_000_000, "budget_mode": "BUDGET_MODE_DAY"})
    plan = prepare(store, "bulk_edit", rows, "admin@adflow.local")
    api = _BudgetApi(live, "adgroup")
    monkeypatch.setattr(bulkedit, "pause_between_batches", _flip_off(store))
    _kind, _base, status = bulkedit.execute_plan(
        store, api, {"plan_id": plan["plan_id"], "digest": plan["digest"]}, "admin@adflow.local"
    )
    assert status == 302
    assert api.chunks == [[f"G{index}" for index in range(20)]]
    view, _code = bulkedit.result_context(store, plan["plan_id"])
    last = next(row for row in view["result"]["rows"] if row["object_id"] == "G20")
    assert last["outcome"] == "blocked"
    assert "khoá ghi thật" in last["reason"].lower()
