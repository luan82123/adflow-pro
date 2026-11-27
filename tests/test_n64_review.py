"""N-64: công tắc Live chặn cả verdict ok, và Guard đọc lại trong consume_plan."""

import json

from appconfig import bind_runtime_config
from writeplan import execute, prepare

A = "7200000000000002001"


def _ok_job(app):
    store = app.extensions["adflow"]["store"]
    jobs = app.extensions["adflow"]["jobs"]
    spec = {
        "campaign": {
            "budget_optimize_on": True,
            "budget": 1_000_000,
            "budget_mode": "BUDGET_MODE_DAY",
            "campaign_name": "N64",
            "operation_status": "DISABLE",
        },
        "adgroup": {},
        "ad": {},
    }
    items = [{"advertiser_id": A, "overrides": {"budget": "1000000", "_item_index": 0}}]
    job_id = store.create_job("N64", spec, items, False)
    jobs._remember_guard(job_id, spec, items)
    app.extensions["adflow"]["config"].mode = "live"
    store.set_setting("allow_live_bulk_writes", "0")
    bind_runtime_config(app.extensions["adflow"]["config"])
    return store, jobs, job_id


def _spy(jobs):
    sent = []
    jobs.runner.call = lambda *args, **kwargs: sent.append("send") or {"ok": True, "created": {}}
    jobs.start = lambda jid: sent.append(f"start:{jid}") or False
    return sent


def test_resume_incomplete_sends_nothing_when_the_switch_is_off(app):
    store, jobs, job_id = _ok_job(app)
    sent = _spy(jobs)
    jobs.resume_incomplete()
    assert sent == []
    assert store.get_job(job_id)["items"][0]["status"] != "success"


def test_resume_after_halt_sends_nothing_when_the_switch_is_off(app):
    store, jobs, job_id = _ok_job(app)
    store.update_job_status(job_id, "stopped")
    sent = _spy(jobs)
    jobs.resume_after_halt(confirmed=True)
    assert sent == []
    assert store.get_job(job_id)["items"][0]["status"] != "success"


def test_run_job_fails_the_item_when_the_switch_is_off(app):
    store, jobs, job_id = _ok_job(app)
    sent = _spy(jobs)
    jobs._run_job(job_id)
    assert sent == []
    item = store.get_job(job_id)["items"][0]
    assert item["status"] == "failed"
    assert "tài khoản thật" in (item.get("error") or "")


def test_late_enable_skips_while_the_switch_is_off_and_keeps_the_arm(app):
    store, jobs, job_id = _ok_job(app)
    calls = []
    jobs.runner._set_operation = lambda *args, **kwargs: calls.append("set") or ""
    jobs.runner._reenable_parents = lambda *args, **kwargs: calls.append("reenable") or ""
    store._write(
        "INSERT INTO launch_claims (version_id, advertiser_id, status, job_id, campaign_id, adgroup_id, ad_id, updated_at) "
        "VALUES ('n64', ?, 'created', ?, '12345', '', '', '2026-01-01 00:00:00')",
        (A, job_id),
    )
    notes, still_live = jobs._restore_live_claim("n64", A, {"mode": ""}, ["Đã tắt campaign 12345 vì trùng"], False)
    assert calls == []
    assert still_live is True
    assert any(row["action"] == "live_write_locked" for row in store.recent_audit())
    created = {"campaign_id": "12345", "adgroup_id": "", "ad_ids": []}
    err = jobs._reenable_if_open(A, created, {"mode": ""})
    assert calls == []
    assert "tài khoản thật" in err
    assert any(row.get("outcome") == "blocked" and row.get("field") == "operation_status" for row in store.list_changes({}))


def test_cap_dropped_inside_consume_does_not_send(app):
    store = app.extensions["adflow"]["store"]
    plan = prepare(
        store,
        "bulk_edit",
        [{"advertiser_id": A, "level": "campaign", "object_id": "25m", "field": "budget", "old": 20_000_000, "new": 25_000_000, "currency": "VND", "verdict": "ok", "reasons": []}],
        "admin@adflow.local",
    )
    real = store.consume_plan

    def wrapped(plan_id, actor, digest, before_commit=None):
        store.set_setting(
            "budget_guard",
            json.dumps({"max_daily": {"campaign": {"VND": 15_000_000}, "adgroup": {"VND": 15_000_000}}, "zero_factor": 5}),
        )
        return real(plan_id, actor, digest, before_commit=before_commit)

    store.consume_plan = wrapped
    sent = []
    result = execute(store, plan["plan_id"], "admin@adflow.local", plan["digest"], True, lambda item: sent.append(item) or {"request_id": "late"})
    assert sent == []
    assert result["ok"] is False
    assert "trần" in result["error"]
    assert store.get_plan(plan["plan_id"])["used_at"] in (None, "")
