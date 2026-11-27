"""M1: Budget Guard chặn hoặc cảnh báo, không sửa body tạo camp."""

import math
import threading

import builder
import mock_tiktok
from app import _execute
from guard import check_budget, check_spec, load_guard
from tests.test_qa_r18 import _csrf, _spec
from tiktok_api import TikTokAPI, TikTokError

A = "7200000000000002001"
B = "7200000000000002003"


def test_check_budget_truth_table():
    config = load_guard(None)
    assert check_budget(config, "adgroup", "VND", 100_000).status == "block"
    assert "tối thiểu" in check_budget(config, "adgroup", "VND", 100_000).reasons[0]
    assert check_budget(config, "adgroup", "VND", 200_000).status == "ok"
    assert check_budget(config, "adgroup", "VND", 50_000_000, old=40_000_000).status == "ok"
    assert check_budget(config, "adgroup", "VND", 50_000_001).status == "block"
    assert "trần" in check_budget(config, "adgroup", "VND", 50_000_001).reasons[0]
    assert check_budget(config, "campaign", "USD", 49).status == "block"
    assert check_budget(config, "campaign", "USD", 50).status == "ok"
    assert check_budget(config, "campaign", "USD", 2000, old=1500).status == "ok"
    assert check_budget(config, "campaign", "USD", 2001).status == "block"
    for bad in (float("nan"), float("inf"), -5, 0, "nope"):
        assert check_budget(config, "adgroup", "VND", bad).status == "block"
        assert "hữu hạn" in check_budget(config, "adgroup", "VND", bad).reasons[0]
    foreign = check_budget(config, "adgroup", "JPY", 1000)
    assert foreign.status == "block"
    assert "JPY" in foreign.reasons[0]
    warn_old = check_budget(config, "adgroup", "VND", 5_000_000, old=1_000_000)
    assert warn_old.status == "warn"
    warn_median = check_budget(config, "adgroup", "USD", 400, peers=(40, 40, 40))
    assert warn_median.status == "warn"
    assert math.isfinite(config.zero_factor)


def test_monitor_over_max_does_not_call_tiktok(app):
    store = app.extensions["adflow"]["store"]
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token(), mode="mock")
    camp = api.campaign_create({"advertiser_id": A, "campaign_name": "M1MAX", "objective_type": "TRAFFIC"})
    api.adgroup_create({"advertiser_id": A, "campaign_id": camp["campaign_id"], "adgroup_name": "Nhom max", "budget": 40_000_000})
    before = len(mock_tiktok.budget_calls())
    note = _execute(api, A, {"action": "increase_budget"}, 50, store=store, actor="scheduler")
    assert "trần" in note
    assert len(mock_tiktok.budget_calls()) == before
    assert store.list_changes({"outcome": "blocked", "advertiser_id": A})


def test_monitor_within_guard_sends_the_new_budget(app):
    store = app.extensions["adflow"]["store"]
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token(), mode="mock")
    camp = api.campaign_create({"advertiser_id": A, "campaign_name": "M1OK", "objective_type": "TRAFFIC"})
    api.adgroup_create({"advertiser_id": A, "campaign_id": camp["campaign_id"], "adgroup_name": "Nhom ok", "budget": 1_000_000})
    note = _execute(api, A, {"action": "increase_budget"}, 10, store=store, actor="scheduler")
    assert note == ""
    sent = mock_tiktok.budget_calls()[-1]
    assert sent[0]["budget"] == 1_100_000.0
    row = store.list_changes({"outcome": "success", "advertiser_id": A})[0]
    assert row["old_value"] == "1000000.0" or row["old_value"].startswith("1000000")
    assert "1100000" in row["new_value"]
    assert row["request_id"]


def test_tiktok_error_is_logged_without_the_token(app, caplog):
    store = app.extensions["adflow"]["store"]
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token(), mode="mock")
    camp = api.campaign_create({"advertiser_id": A, "campaign_name": "M1ERR", "objective_type": "TRAFFIC"})
    api.adgroup_create({"advertiser_id": A, "campaign_id": camp["campaign_id"], "adgroup_name": "Nhom err", "budget": 1_000_000})
    token = "M1TOKEN" + "UNIQUE" + "884422"
    store.save_token(token, [A])

    def boom(self, advertiser_id, budget_mode, rows):
        raise TikTokError(f"access_token={token} that bai", code=40002, request_id="rid-m1-err")

    original = TikTokAPI.adgroup_budgets_update
    TikTokAPI.adgroup_budgets_update = boom
    try:
        note = _execute(api, A, {"action": "increase_budget"}, 10, store=store, actor="scheduler")
    finally:
        TikTokAPI.adgroup_budgets_update = original
    assert token not in note
    row = store.list_changes({"outcome": "error", "advertiser_id": A})[0]
    assert row["tiktok_code"] == "40002"
    assert row["request_id"] == "rid-m1-err"
    blob = " ".join(str(value) for value in row.values())
    assert token not in blob
    assert token not in caplog.text


def test_over_max_account_is_skipped_and_warn_needs_confirm(client, app):
    store = app.extensions["adflow"]["store"]
    token = _csrf(client, "/campaigns/new")
    form = {
        "csrf": token,
        "action": "use",
        "mode": "manual",
        "objective": "TRAFFIC",
        "campaign_name": "M1BULK",
        "ad_texts": "Noi dung",
        "landing_url": "https://shop.example/m1",
        "video_id": "vid-1",
        "identity_mode": "custom",
        "custom_display_name": "AdFlow",
        "budget_level": "adgroup",
        "budget_VND": "1000000",
        "budget_USD": "2000000",
    }
    rows = store.list_accounts()
    for row in rows:
        if row["advertiser_id"] == B:
            row["currency"] = "USD"
    store.replace_accounts(rows)
    assert client.post("/wizard", data=form, follow_redirects=False).status_code == 302
    before = len(store.list_jobs())
    blocked = client.post(
        "/bulk",
        data={
            "csrf": token,
            "action": "run",
            "enabled": [A, B],
            "job_name": "M1 block",
        },
        follow_redirects=False,
    )
    assert blocked.status_code == 302
    jobs = store.list_jobs()
    assert len(jobs) == before + 1
    item_ids = [item["advertiser_id"] for item in store.get_job(jobs[0]["id"])["items"]]
    assert A in item_ids
    assert B not in item_ids
    from tests.test_adflow import _wait_job

    finished = _wait_job(client, jobs[0]["id"])
    assert finished["items"][0]["status"] == "success"
    created = store.list_changes({"advertiser_id": A, "outcome": "success"})
    assert any(row["field"] == "create" and row["new_value"] and row["request_id"] for row in created)
    form["budget_USD"] = "500"
    assert client.post("/wizard", data=form, follow_redirects=False).status_code == 302
    warned = client.post(
        "/bulk",
        data={
            "csrf": token,
            "action": "run",
            "enabled": [A, B],
            "job_name": "M1 warn",
        },
        follow_redirects=True,
    )
    assert "xác nhận lần 2" in warned.get_data(as_text=True)
    assert len(store.list_jobs()) == before + 1


def test_dry_run_keeps_old_keys_and_adds_guard(client):
    token = _csrf(client, "/campaigns/new")
    response = client.post(
        "/api/dry-run",
        data={"csrf": token, "objective_type": "TRAFFIC", "campaign_name": "Xem", "budget": "1000000", "adgroup_name": "N", "ad_name": "Q"},
    )
    body = response.get_json()
    assert "ok" in body and "errors" in body and "payloads" in body
    assert body["guard"]["status"] in ("ok", "warn", "block")


def test_confirm_plan_partial_renders(app):
    html = app.test_client().get("/campaigns/new")
    with app.test_request_context("/"):
        from flask import render_template

        page = render_template(
            "bulk_edit_preview.html",
            plan={
                "plan_id": "plan-rc",
                "digest": "digest-rc",
                "action": "budget",
                "level": "campaign",
                "needs_second_confirm": True,
                "rows": [
                    {
                        "old": 1,
                        "new": 9,
                        "field": "budget",
                        "currency": "VND",
                        "object_id": "1",
                        "object_name": "QC",
                        "verdict": {"status": "warn", "reasons": ["gấp 5 lần"]},
                    }
                ],
            },
            write_block="",
            live_write_enabled=True,
        )
    assert "Budget Guard" in page
    assert "warn" in page
    assert 'name="csrf"' in page
    assert 'name="plan_id"' in page
    assert 'name="digest"' in page
    assert 'name="second_confirm"' in page
    assert html.status_code == 200


def test_spec_guard_does_not_rewrite_the_body():
    config = load_guard(None)
    spec = _spec("GIU")
    before = spec["campaign"]["budget"]
    check_spec(config, spec, {"currency": "VND"})
    assert spec["campaign"]["budget"] == before
