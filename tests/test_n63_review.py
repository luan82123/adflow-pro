"""R63: công tắc Live chặn mọi ghi tiền, Guard đọc lại lúc chạy, xác nhận theo từng tiền tệ."""

import json

from appconfig import bind_runtime_config
from bulkedit import _confirm_ok, _plan_context
from guard import check_budget, load_guard
from tests.test_n62_r62 import _campaigns, _draft
from tests.test_qa_r18 import _csrf
from tiktok_api import TikTokAPI
from writeplan import execute, prepare

A = "7200000000000002001"


def _live_off(app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    store.set_setting("allow_live_bulk_writes", "0")
    bind_runtime_config(None)
    monkeypatch.setenv("ADFLOW_MODE", "live")
    return store


def test_live_write_block_empty_string_does_not_lock_the_buttons(app):
    with app.test_request_context("/campaigns"):
        from flask import render_template

        rows = [{"advertiser_id": A, "object_id": "1", "name": "QC", "status": "ENABLE", "budget": 1, "currency": "VND", "level": "campaign"}]
        open_page = render_template("campaigns_manage.html", mode="live", write_block="", live_write_enabled=True, rows=rows)
        locked = render_template("campaigns_manage.html", mode="live", write_block="Ghi trên tài khoản thật đang tắt.", live_write_enabled=False, rows=rows)
        switched_off = render_template("campaigns_manage.html", mode="live", live_write_enabled=False, rows=rows)
    assert 'id="bulk-budget"' in open_page
    assert 'id="bulk-budget" data-open-dialog="budget-dialog" data-needs-selection disabled' not in open_page
    assert "disabled" in locked[locked.find('id="bulk-budget"') : locked.find('id="bulk-budget"') + 180]
    assert "Chưa mở ghi" in switched_off or "khoá" in switched_off.lower() or "tắt" in switched_off.lower()


def test_live_switch_off_does_not_enqueue_a_create(client, app, monkeypatch):
    store = _live_off(app, monkeypatch)
    before = len(store.list_jobs())
    token = _draft(client, store, "N6301")
    response = client.post(
        "/bulk",
        data={"csrf": token, "action": "run", "enabled": A, "guard_confirm": "1", "job_name": "khong duoc tao"},
        follow_redirects=True,
    )
    text = response.get_data(as_text=True)
    assert "tài khoản thật" in text
    assert len(store.list_jobs()) == before
    assert "/jobs/1" not in (response.request.path or "")


def test_live_switch_off_is_inside_the_single_gate(app, monkeypatch):
    """Mọi đường ghi tiền gọi authorize_money_write; cổng từ chối khi công tắc tắt."""
    from guard import authorize_money_write

    store = _live_off(app, monkeypatch)
    message = authorize_money_write([], confirmed=True, store=store)
    assert "tài khoản thật" in message
    store.set_setting("allow_live_bulk_writes", "1")
    assert authorize_money_write([], confirmed=True, store=store) == ""


def test_each_money_entry_respects_the_live_switch(client, app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token(), mode="mock")
    before_campaigns = len(_campaigns(api))
    token = _draft(client, store, "N6301B")
    dry = client.post("/bulk", data={"csrf": token, "dry_run": "1", "enabled": A, "job_name": "dry"}, follow_redirects=False)
    assert dry.status_code == 302
    job_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    from tests.test_adflow import _wait_job

    _wait_job(client, job_id)
    _live_off(app, monkeypatch)
    real = client.post(f"/jobs/{job_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert "tài khoản thật" in real.get_data(as_text=True)
    direct = client.post("/run-real", data={"csrf": token, "enabled": A, "guard_confirm": "1", "job_name": "direct"}, follow_redirects=True)
    assert "tài khoản thật" in direct.get_data(as_text=True)
    plan = prepare(
        store,
        "bulk_edit",
        [{"advertiser_id": A, "level": "campaign", "object_id": "1", "field": "operation_status", "old": "DISABLE", "new": "ENABLE", "currency": "VND", "verdict": "ok", "reasons": []}],
        "admin@adflow.local",
    )
    sent = []
    refused = execute(store, plan["plan_id"], "admin@adflow.local", plan["digest"], True, lambda item: sent.append(item) or {"request_id": "no"})
    assert refused["ok"] is False
    assert sent == []
    assert store.get_plan(plan["plan_id"])["used_at"] in (None, "")
    assert len(_campaigns(api)) == before_campaigns


def test_execute_refuses_when_the_cap_drops_and_leaves_the_plan_unused(app):
    store = app.extensions["adflow"]["store"]
    plan = prepare(
        store,
        "bulk_edit",
        [{"advertiser_id": A, "level": "campaign", "object_id": "25m", "field": "budget", "old": 20_000_000, "new": 25_000_000, "currency": "VND", "verdict": "ok", "reasons": []}],
        "admin@adflow.local",
    )
    store.set_setting(
        "budget_guard",
        json.dumps({"max_daily": {"campaign": {"VND": 15_000_000, "USD": 2000, "GBP": 2000, "EUR": 2000}, "adgroup": {"VND": 15_000_000, "USD": 2000, "GBP": 2000, "EUR": 2000}}, "zero_factor": 5}),
    )
    sent = []
    result = execute(store, plan["plan_id"], "admin@adflow.local", plan["digest"], True, lambda item: sent.append(item) or {"request_id": "late"})
    assert result["ok"] is False
    assert "trần" in result["error"]
    assert sent == []
    assert store.get_plan(plan["plan_id"])["used_at"] in (None, "")


def test_execute_refuses_a_new_warning_without_second_confirm(app):
    store = app.extensions["adflow"]["store"]
    plan = prepare(
        store,
        "bulk_edit",
        [{"advertiser_id": A, "level": "campaign", "object_id": "warn", "field": "budget", "old": 10_000_000, "new": 12_000_000, "currency": "VND", "verdict": "ok", "reasons": []}],
        "admin@adflow.local",
    )
    store.set_setting(
        "budget_guard",
        json.dumps({"max_daily": {"campaign": {"VND": 50_000_000}, "adgroup": {"VND": 50_000_000}}, "zero_factor": 1.1}),
    )
    result = execute(store, plan["plan_id"], "admin@adflow.local", plan["digest"], False, lambda item: {"request_id": "no"})
    assert result["ok"] is False
    assert "xác nhận" in result["error"].lower()
    assert store.get_plan(plan["plan_id"])["used_at"] in (None, "")


def test_resumed_job_cannot_use_guard_confirmed_to_beat_a_new_block(app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    spec = {"campaign": {"budget_optimize_on": True, "budget": 1_000_000, "budget_mode": "BUDGET_MODE_DAY", "campaign_name": "N63"}, "adgroup": {}, "ad": {}}
    job_id = store.create_job("N63 resume", spec, [{"advertiser_id": A, "overrides": {"budget": "25000000"}}], False)
    store.set_setting(f"guard_confirmed:{job_id}", "1")
    store.set_setting(
        "budget_guard",
        json.dumps({"max_daily": {"campaign": {"VND": 15_000_000}, "adgroup": {"VND": 15_000_000}}, "zero_factor": 5}),
    )
    calls = []
    jobs = app.extensions["adflow"]["jobs"]
    jobs.runner.call = lambda *args, **kwargs: calls.append("send") or {"ok": True}
    jobs._run_job(job_id)
    assert calls == []
    item = store.get_job(job_id)["items"][0]
    assert item["status"] == "failed"
    assert "trần" in (item.get("error") or "")


def test_a_changed_warning_is_not_auto_resumed(app):
    store = app.extensions["adflow"]["store"]
    spec = {
        "campaign": {"budget_optimize_on": True, "budget": 200_000, "budget_mode": "BUDGET_MODE_DAY", "campaign_name": "N63W"},
        "adgroup": {},
        "ad": {},
    }
    items = [{"advertiser_id": A, "overrides": {"budget": "200000"}}]
    job_id = store.create_job("N63 warn", spec, items, False)
    jobs = app.extensions["adflow"]["jobs"]
    jobs._remember_guard(job_id, spec, items)
    store.set_setting(
        "budget_minimums",
        json.dumps({"campaign_daily": {"USD": 50, "GBP": 50, "EUR": 50, "VND": 800_000}, "adgroup_daily": {"USD": 20, "GBP": 20, "EUR": 20, "VND": 200_000}}),
    )
    started = []
    jobs.start = lambda jid: started.append(jid) or False
    jobs.resume_incomplete()
    assert started == []
    assert jobs._resume_decision(store.get_job(job_id), user_confirmed=False)
    assert jobs._resume_decision(store.get_job(job_id), user_confirmed=True) == ""


def test_second_confirm_is_per_currency(app):
    """Xác nhận lần 2 theo từng tiền tệ. Không lấy max() xuyên USD và VND."""
    rows = [
        {"field": "budget", "verdict": "warn", "currency": "USD", "new": 2000, "old": 100, "reasons": ["gấp 5"]},
        {"field": "budget", "verdict": "warn", "currency": "VND", "new": 10_000_000, "old": 100_000, "reasons": ["gấp 5"]},
    ]
    plan = _plan_context(
        app.extensions["adflow"]["store"],
        {"plan_id": "p", "digest": "d", "rows": rows, "needs_second_confirm": True, "warn_count": 2, "blocked_count": 0},
        "budget",
        "adgroup",
        "%",
    )
    labelled = {(item["currency"], item["amount"]) for item in plan["confirm_by_currency"]}
    assert labelled == {("USD", 2000.0), ("VND", 10_000_000.0)}
    form = {"second_confirm": "1", "second_confirm_value": "10000000"}
    assert _confirm_ok(rows, form, True)
    both = {"second_confirm": "1", "second_confirm_USD": "2000", "second_confirm_VND": "10000000"}
    assert _confirm_ok(rows, both, True) == ""


def test_under_settings_min_warns_when_above_the_api_floor():
    config = load_guard(None)
    config.minimums["adgroup_daily"]["VND"] = 300_000
    verdict = check_budget(config, "adgroup", "VND", 250_000, old=250_000)
    assert verdict.status == "warn"
    below = check_budget(config, "adgroup", "VND", 100_000, old=100_000)
    assert below.status == "block"


def test_eur_minimum_is_saved_from_the_form(client, app):
    store = app.extensions["adflow"]["store"]
    token = _csrf(client, "/settings")
    client.post("/settings", data={"csrf": token, "action": "minimums", "min_campaign_daily_EUR": "80"}, follow_redirects=True)
    saved = json.loads(store.get_setting("budget_minimums"))
    assert saved["campaign_daily"]["EUR"] == 80


def test_change_log_keeps_currency_for_the_money_filter(app):
    store = app.extensions["adflow"]["store"]
    store.log_change(actor="a", source="bulk_edit", mode="mock", field="budget", old_value="1000", new_value="2000", outcome="success", currency="USD")
    row = store.list_changes({})[0]
    assert row["currency"] == "USD"
    with app.test_request_context("/changes"):
        from flask import render_template

        page = render_template("changes.html", rows=[row], filters={}, page=1)
    assert "2,000.00 USD" in page
    assert "2.000 VND" not in page


def test_csv_cell_quotes_a_formula_after_space_or_tab():
    from app import csv_cell

    assert csv_cell(" =1+1").startswith("'")
    assert csv_cell("\t=cmd").startswith("'")
    assert csv_cell("an toan") == "an toan"
