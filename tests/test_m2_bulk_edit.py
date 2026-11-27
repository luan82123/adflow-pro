"""M2: bật/tắt và sửa ngân sách hàng loạt, có xác nhận. Chỉ mock."""

import json
import sqlite3
from pathlib import Path

import mock_tiktok
from appconfig import bind_runtime_config
from tests.test_qa_r18 import _csrf
from tiktok_api import TikTokAPI

A = "7200000000000002001"
B = "7200000000000002003"
DIE = "7200000000000002005"


def _api(app):
    store = app.extensions["adflow"]["store"]
    config = app.extensions["adflow"]["config"]
    return store, TikTokAPI(config.api_base, store.read_token(), mode="mock")


def _campaign(api, advertiser, name, **extra):
    body = {
        "advertiser_id": advertiser,
        "campaign_name": name,
        "objective_type": "TRAFFIC",
        "operation_status": "ENABLE",
        "budget": 1_000_000,
        "budget_mode": "BUDGET_MODE_TOTAL",
        "budget_optimize_on": True,
    }
    body.update(extra)
    return api.campaign_create(body)["campaign_id"]


def _group(api, advertiser, campaign_id, name, **extra):
    body = {
        "advertiser_id": advertiser,
        "campaign_id": campaign_id,
        "adgroup_name": name,
        "operation_status": "ENABLE",
        "budget": 1_000_000,
        "budget_mode": "BUDGET_MODE_TOTAL",
    }
    body.update(extra)
    return api.adgroup_create(body)["adgroup_id"]


def _refresh(client, level="campaign"):
    assert client.get(f"/campaigns?refresh=1&level={level}").status_code == 200


def _preview(client, token, level, ids, action, **extra):
    data = {"csrf": token, "level": level, "action": action, "items": ids}
    data.update(extra)
    return client.post("/campaigns/bulk/preview", data=data)


def _plans(store):
    return store._all("SELECT * FROM write_plans ORDER BY rowid DESC")


def test_replay_wrong_digest_actor_and_expiry_do_not_write(client, app):
    store, api = _api(app)
    object_id = _campaign(api, A, "M2-replay")
    _refresh(client)
    token = _csrf(client, "/campaigns")
    preview = _preview(client, token, "campaign", [f"{A}:{object_id}"], "disable")
    assert preview.status_code == 200
    plan = _plans(store)[0]
    before = len(mock_tiktok.status_calls())
    first = client.post(
        "/campaigns/bulk/execute",
        data={"csrf": token, "plan_id": plan["plan_id"], "digest": plan["digest"]},
    )
    assert first.status_code == 302
    assert len(mock_tiktok.status_calls()) == before + 1
    again = client.post(
        "/campaigns/bulk/execute",
        data={"csrf": token, "plan_id": plan["plan_id"], "digest": plan["digest"]},
    )
    assert again.status_code == 409
    assert len(mock_tiktok.status_calls()) == before + 1
    object_two = _campaign(api, A, "M2-digest")
    _refresh(client)
    _preview(client, token, "campaign", [f"{A}:{object_two}"], "disable")
    other = _plans(store)[0]
    bad = client.post(
        "/campaigns/bulk/execute",
        data={"csrf": token, "plan_id": other["plan_id"], "digest": "not-the-digest"},
    )
    assert bad.status_code == 409
    store._write("UPDATE write_plans SET actor = ? WHERE plan_id = ?", ("someone-else", other["plan_id"]))
    wrong_actor = client.post(
        "/campaigns/bulk/execute",
        data={"csrf": token, "plan_id": other["plan_id"], "digest": other["digest"]},
    )
    assert wrong_actor.status_code == 409
    object_three = _campaign(api, A, "M2-expire")
    _refresh(client)
    _preview(client, token, "campaign", [f"{A}:{object_three}"], "disable")
    expired = _plans(store)[0]
    store._write("UPDATE write_plans SET expires_at = ? WHERE plan_id = ?", ("2000-01-01 00:00:00", expired["plan_id"]))
    assert client.post(
        "/campaigns/bulk/execute",
        data={"csrf": token, "plan_id": expired["plan_id"], "digest": expired["digest"]},
    ).status_code == 409
    assert client.post(
        "/campaigns/bulk/execute",
        data={"csrf": token, "plan_id": "missing-plan", "digest": "x"},
    ).status_code == 409
    assert len(mock_tiktok.status_calls()) == before + 1


def test_second_confirm_must_match_before_any_call(client, app):
    store, api = _api(app)
    object_id = _campaign(api, A, "M2-warn", budget=1_000_000, budget_mode="BUDGET_MODE_TOTAL")
    _refresh(client)
    token = _csrf(client, "/campaigns")
    page = _preview(
        client, token, "campaign", [f"{A}:{object_id}"], "budget", budget_op="inc_pct", budget_value="400"
    )
    assert page.status_code == 200
    assert 'name="second_confirm"' in page.get_data(as_text=True)
    plan = _plans(store)[0]
    assert int(plan["needs_second_confirm"]) == 1
    before = len(mock_tiktok.campaign_budget_calls())
    missing = client.post(
        "/campaigns/bulk/execute",
        data={"csrf": token, "plan_id": plan["plan_id"], "digest": plan["digest"]},
    )
    assert missing.status_code == 400
    wrong = client.post(
        "/campaigns/bulk/execute",
        data={
            "csrf": token,
            "plan_id": plan["plan_id"],
            "digest": plan["digest"],
            "second_confirm": "1",
            "second_confirm_value": "1",
        },
    )
    assert wrong.status_code == 400
    dotted = client.post(
        "/campaigns/bulk/execute",
        data={
            "csrf": token,
            "plan_id": plan["plan_id"],
            "digest": plan["digest"],
            "second_confirm": "1",
            "second_confirm_value": "5.000.000",
        },
    )
    assert dotted.status_code == 302
    assert store.get_plan(plan["plan_id"])["used_at"]
    assert len(mock_tiktok.campaign_budget_calls()) == before + 1
    quiet = _campaign(api, A, "M2-quiet", budget=1_000_000)
    _refresh(client)
    small = _preview(client, token, "campaign", [f"{A}:{quiet}"], "budget", budget_op="inc_pct", budget_value="10")
    assert 'name="second_confirm"' not in small.get_data(as_text=True)


def test_percent_is_clamped_and_over_max_never_calls(client, app):
    store, api = _api(app)
    high = _campaign(api, A, "M2-clamp", budget=1_000_000)
    huge = _campaign(api, A, "M2-max", budget=40_000_000)
    low = _campaign(api, A, "M2-floor", budget=20_000_000)
    _refresh(client)
    token = _csrf(client, "/campaigns")
    _preview(client, token, "campaign", [f"{A}:{high}"], "budget", budget_op="inc_pct", budget_value="1001")
    raised = json_of(store)
    assert raised["new"] == 11_000_000
    assert "1000" in raised["op_label"]
    _preview(client, token, "campaign", [f"{A}:{low}"], "budget", budget_op="dec_pct", budget_value="100")
    dropped = json_of(store)
    assert dropped["new"] == 200_000.0 or dropped["new"] == 200000
    before = len(mock_tiktok.campaign_budget_calls())
    _preview(client, token, "campaign", [f"{A}:{huge}"], "budget", budget_op="inc_pct", budget_value="50")
    blocked = _plans(store)[0]
    done = client.post(
        "/campaigns/bulk/execute",
        data={"csrf": token, "plan_id": blocked["plan_id"], "digest": blocked["digest"]},
    )
    assert done.status_code == 302
    assert len(mock_tiktok.campaign_budget_calls()) == before


def test_fixed_amount_rejects_mixed_currency_but_percent_runs(client, app):
    store, api = _api(app)
    store._write("UPDATE ad_accounts SET currency = ? WHERE advertiser_id = ?", ("USD", B))
    left = _campaign(api, A, "M2-vnd", budget=1_000_000)
    right = _campaign(api, B, "M2-usd", budget=100)
    _refresh(client)
    token = _csrf(client, "/campaigns")
    before = len(_plans(store))
    mixed = _preview(
        client,
        token,
        "campaign",
        [f"{A}:{left}", f"{B}:{right}"],
        "budget",
        budget_op="set",
        budget_value="5000000",
    )
    assert mixed.status_code == 400
    assert "tiền tệ" in mixed.get_data(as_text=True)
    assert len(_plans(store)) == before
    percent = _preview(
        client,
        token,
        "campaign",
        [f"{A}:{left}", f"{B}:{right}"],
        "budget",
        budget_op="inc_pct",
        budget_value="10",
    )
    assert percent.status_code == 200
    assert len(_plans(store)) == before + 1


def test_changed_value_between_preview_and_execute_is_not_written(client, app):
    store, api = _api(app)
    object_id = _campaign(api, A, "M2-drift", budget=1_000_000)
    _refresh(client)
    token = _csrf(client, "/campaigns")
    _preview(client, token, "campaign", [f"{A}:{object_id}"], "budget", budget_op="inc_pct", budget_value="10")
    plan = _plans(store)[0]
    for row in mock_tiktok.STATE["campaigns"]:
        if str(row.get("campaign_id")) == object_id:
            row["budget"] = 1_500_000
    before = len(mock_tiktok.campaign_budget_calls())
    response = client.post(
        "/campaigns/bulk/execute",
        data={"csrf": token, "plan_id": plan["plan_id"], "digest": plan["digest"]},
    )
    assert response.status_code == 409
    assert "xem trước" in response.get_data(as_text=True)
    assert store.get_plan(plan["plan_id"])["used_at"] in (None, "")
    assert len(mock_tiktok.campaign_budget_calls()) == before


def test_forty_five_status_updates_use_three_batches(client, app, monkeypatch):
    store, api = _api(app)
    pauses = []
    monkeypatch.setattr("bulkedit.pause_between_batches", lambda: pauses.append(1))
    ids = [_campaign(api, A, f"M2-batch-{index}") for index in range(45)]
    _refresh(client)
    token = _csrf(client, "/campaigns")
    _preview(client, token, "campaign", [f"{A}:{object_id}" for object_id in ids], "disable")
    plan = _plans(store)[0]
    before = len(mock_tiktok.status_calls())
    response = client.post(
        "/campaigns/bulk/execute",
        data={"csrf": token, "plan_id": plan["plan_id"], "digest": plan["digest"]},
    )
    assert response.status_code == 302
    calls = mock_tiktok.status_calls()[before:]
    assert len(calls) == 3
    assert all(len(call["ids"]) <= 20 for call in calls)
    assert sum(len(call["ids"]) for call in calls) == 45
    assert pauses == [1, 1]
    assert all(call["status"] != "DELETE" for call in mock_tiktok.status_calls())


def test_partial_failure_retry_skips_ambiguous_rows(client, app):
    store, api = _api(app)
    ok_id = _campaign(api, A, "M2-ok")
    bad_id = _campaign(api, A, "M2-bad")
    ambiguous_id = _campaign(api, A, "M2-amb")
    _refresh(client)
    token = _csrf(client, "/campaigns")
    mock_tiktok.set_fail_ids(
        {
            bad_id: {"message": "tu choi dong nay"},
            ambiguous_id: {"message": "khong ro", "ambiguous": True},
        }
    )
    _preview(client, token, "campaign", [f"{A}:{ok_id}", f"{A}:{bad_id}", f"{A}:{ambiguous_id}"], "disable")
    plan = _plans(store)[0]
    moved = client.post(
        "/campaigns/bulk/execute",
        data={"csrf": token, "plan_id": plan["plan_id"], "digest": plan["digest"]},
        follow_redirects=True,
    )
    page = moved.get_data(as_text=True)
    assert "Thành công" in page
    assert "chưa tắt được" in page
    assert f'name="items" value="{A}:{bad_id}"' not in page
    assert f'name="items" value="{A}:{ambiguous_id}"' not in page
    assert f'name="items" value="{A}:{ok_id}"' not in page
    mock_tiktok.set_fail_ids({})
    before = len(_plans(store))
    retry = client.post(
        "/campaigns/bulk/retry",
        data={"csrf": token, "plan_id": plan["plan_id"], "items": [f"{A}:{bad_id}", f"{A}:{ambiguous_id}", f"{A}:{ok_id}"]},
    )
    assert retry.status_code == 400
    assert len(_plans(store)) == before


def test_live_mode_refuses_execute_and_retry(client, app, monkeypatch):
    store, api = _api(app)
    object_id = _campaign(api, A, "M2-live")
    _refresh(client)
    token = _csrf(client, "/campaigns")
    _preview(client, token, "campaign", [f"{A}:{object_id}"], "disable")
    plan = _plans(store)[0]
    config = app.extensions["adflow"]["config"]
    store.set_setting("allow_live_bulk_writes", "0")
    bind_runtime_config(None)
    monkeypatch.setenv("ADFLOW_MODE", "live")
    try:
        before = len(mock_tiktok.status_calls())
        refused = client.post(
            "/campaigns/bulk/execute",
            data={"csrf": token, "plan_id": plan["plan_id"], "digest": plan["digest"]},
        )
        assert refused.status_code == 403
        retry = client.post("/campaigns/bulk/retry", data={"csrf": token, "plan_id": plan["plan_id"], "items": [f"{A}:{object_id}"]})
        assert retry.status_code == 403
        assert len(mock_tiktok.status_calls()) == before
        assert store.get_plan(plan["plan_id"])["used_at"] in (None, "")
    finally:
        bind_runtime_config(config)


def test_errors_do_not_leak_the_token(client, app, caplog):
    store, api = _api(app)
    object_id = _campaign(api, A, "M2-token")
    _refresh(client)
    token = "M2TOKEN" + "UNIQUE" + "7711"
    store.set_secret_setting("app_secret", token)
    mock_tiktok.set_fail_ids({object_id: {"message": "loi " + token + " that bai"}})
    csrf = _csrf(client, "/campaigns")
    _preview(client, csrf, "campaign", [f"{A}:{object_id}"], "disable")
    plan = _plans(store)[0]
    page = client.post(
        "/campaigns/bulk/execute",
        data={"csrf": csrf, "plan_id": plan["plan_id"], "digest": plan["digest"]},
        follow_redirects=True,
    )
    assert token not in page.get_data(as_text=True)
    assert token not in caplog.text
    blob = Path(store.db_path).read_bytes()
    assert token.encode() not in blob
    exported = client.get("/changes?export=csv")
    assert token not in exported.get_data(as_text=True)


def test_die_smart_and_non_cbo_are_not_sent(client, app):
    store, api = _api(app)
    dead = _campaign(api, DIE, "M2-die", operation_status="DISABLE")
    plain = _campaign(api, A, "M2-plain", budget_optimize_on=False, budget_mode="BUDGET_MODE_DAY")
    smart = api.smart_plus_campaign_create(
        {
            "advertiser_id": A,
            "campaign_name": "M2-smart",
            "objective_type": "TRAFFIC",
            "operation_status": "ENABLE",
            "budget": 1_000_000,
            "budget_mode": "BUDGET_MODE_DAY",
            "budget_optimize_on": True,
        }
    )["campaign_id"]
    _refresh(client)
    token = _csrf(client, "/campaigns")
    before_status = len(mock_tiktok.status_calls())
    before_budget = len(mock_tiktok.campaign_budget_calls())
    _preview(client, token, "campaign", [f"{DIE}:{dead}"], "enable")
    enabled = _plans(store)[0]
    assert client.post("/campaigns/bulk/execute", data={"csrf": token, "plan_id": enabled["plan_id"], "digest": enabled["digest"]}).status_code == 302
    _preview(client, token, "campaign", [f"{A}:{plain}", f"{A}:{smart}"], "budget", budget_op="set", budget_value="1500000")
    edited = _plans(store)[0]
    assert client.post("/campaigns/bulk/execute", data={"csrf": token, "plan_id": edited["plan_id"], "digest": edited["digest"]}).status_code == 302
    assert len(mock_tiktok.status_calls()) == before_status
    assert len(mock_tiktok.campaign_budget_calls()) == before_budget
    assert all(call["status"] != "DELETE" for call in mock_tiktok.status_calls())


def test_daily_adgroup_uses_scheduled_budget_and_lifetime_uses_budget(client, app):
    store, api = _api(app)
    campaign_id = _campaign(api, A, "M2-parent")
    daily = _group(api, A, campaign_id, "Ngay", budget_mode="BUDGET_MODE_DAY", budget=1_000_000)
    dynamic = _group(api, A, campaign_id, "Linh hoat", budget_mode="BUDGET_MODE_DYNAMIC_DAILY_BUDGET", budget=1_000_000)
    lifetime = _group(api, A, campaign_id, "Doi", budget_mode="BUDGET_MODE_TOTAL", budget=1_000_000)
    _refresh(client, "adgroup")
    token = _csrf(client, "/campaigns")
    page = _preview(client, token, "adgroup", [f"{A}:{daily}"], "budget", budget_op="set", budget_value="1200000")
    assert "00:00" in page.get_data(as_text=True)
    plan = _plans(store)[0]
    assert client.post("/campaigns/bulk/execute", data={"csrf": token, "plan_id": plan["plan_id"], "digest": plan["digest"]}).status_code == 302
    sent = mock_tiktok.budget_calls()[-1][0]
    assert sent["scheduled_budget"] == 1_200_000
    assert "budget" not in sent
    result = client.get(f"/campaigns/bulk/result/{plan['plan_id']}")
    assert "00:00" in result.get_data(as_text=True)
    _preview(client, token, "adgroup", [f"{A}:{dynamic}"], "budget", budget_op="set", budget_value="1300000")
    plan = _plans(store)[0]
    client.post("/campaigns/bulk/execute", data={"csrf": token, "plan_id": plan["plan_id"], "digest": plan["digest"]})
    assert "scheduled_budget" in mock_tiktok.budget_calls()[-1][0]
    _preview(client, token, "adgroup", [f"{A}:{lifetime}"], "budget", budget_op="set", budget_value="1400000")
    plan = _plans(store)[0]
    client.post("/campaigns/bulk/execute", data={"csrf": token, "plan_id": plan["plan_id"], "digest": plan["digest"]})
    assert mock_tiktok.budget_calls()[-1][0]["budget"] == 1_400_000


def test_old_database_gains_campaign_cache_without_losing_rows(tmp_path):
    path = Path(tmp_path) / "m1.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute("INSERT INTO settings (key, value) VALUES ('kept', 'yes')")
    conn.commit()
    conn.close()
    from storage import Storage

    first = Storage(path, b"0" * 32)
    assert first.get_setting("kept") == "yes"
    first.close() if hasattr(first, "close") else None
    second = Storage(path, b"0" * 32)
    assert second.get_setting("kept") == "yes"
    assert second.list_campaign_cache() == []
    third = Storage(path, b"0" * 32)
    assert third.get_setting("kept") == "yes"


def json_of(store):
    return json.loads(_plans(store)[0]["items_json"])[0]
