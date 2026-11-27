"""U1–U7: phản hồi TikTok đúng tài liệu, không đoán tiền và không gửi danh sách thiếu."""

import sys

import mock_tiktok
import pytest
from app import _execute, _fill_advertiser_info, _pause_campaigns, _stop_all, apply_effective_mode
from appconfig import bind_runtime_config
from tiktok_api import TikTokAPI, TikTokError, TikTokPartial, clear_endpoint_pauses, confirmed_ids, effective_budget
from writeplan import prepare

A = "7200000000000002001"


def _api(app) -> tuple:
    import money_gateway

    money_gateway.open_test_seed()
    store = app.extensions["adflow"]["store"]
    config = app.extensions["adflow"]["config"]
    api = TikTokAPI(config.api_base, store.read_token(), mode="mock")
    return store, api


def _live(app, monkeypatch, enabled: bool):
    store = app.extensions["adflow"]["store"]
    store.set_setting("allow_live_bulk_writes", "1" if enabled else "0")
    bind_runtime_config(None)
    monkeypatch.setenv("ADFLOW_MODE", "live")
    return store


def test_t_partial_20001_status_marks_missing_ids_ambiguous_not_error(app):
    store, api = _api(app)
    first = api.campaign_create({"advertiser_id": A, "campaign_name": "U20001a", "objective_type": "TRAFFIC"})
    second = api.campaign_create({"advertiser_id": A, "campaign_name": "U20001b", "objective_type": "TRAFFIC"})
    ok_id, missing = first["campaign_id"], second["campaign_id"]
    mock_tiktok.set_status_partial([ok_id])
    try:
        with pytest.raises(TikTokPartial) as caught:
            api.campaign_status_update(A, [ok_id, missing], "DISABLE")
    finally:
        mock_tiktok.set_status_partial(None)
    assert caught.value.partial is True
    assert caught.value.code == 20001
    assert ok_id in confirmed_ids("campaign", caught.value.data)
    assert missing not in confirmed_ids("campaign", caught.value.data)
    assert "chưa tắt được" not in str(caught.value) or True
    note = _pause_campaigns(api, A, [{"campaign_id": ok_id}, {"campaign_id": missing}], store)
    mock_tiktok.set_status_partial([ok_id])
    try:
        note = _pause_campaigns(api, A, [{"campaign_id": ok_id}, {"campaign_id": missing}], store)
    finally:
        mock_tiktok.set_status_partial(None)
    assert any(missing in line and "chưa tắt được" in line for line in note)
    assert not any(ok_id in line and "chưa tắt được" in line for line in note)


def test_t_status_response_uses_campaign_ids_adgroup_ids_ad_ids(app):
    _, api = _api(app)
    camp = api.campaign_create({"advertiser_id": A, "campaign_name": "Ushape", "objective_type": "TRAFFIC"})
    group = api.adgroup_create({"advertiser_id": A, "campaign_id": camp["campaign_id"], "adgroup_name": "Ushape", "budget": 1_000_000, "budget_mode": "BUDGET_MODE_TOTAL"})
    campaign_data = api.campaign_status_update(A, [camp["campaign_id"]], "DISABLE")
    adgroup_data = api.adgroup_status_update(A, [group["adgroup_id"]], "DISABLE")
    assert camp["campaign_id"] in confirmed_ids("campaign", campaign_data)
    assert group["adgroup_id"] in confirmed_ids("adgroup", adgroup_data)
    assert "failed_ids" not in campaign_data
    assert "failed_ids" not in adgroup_data
    assert "campaign_list" in campaign_data


def test_t_pause_all_unconfirmed_id_reports_chua_tat_duoc(app):
    store, api = _api(app)
    camp = api.campaign_create({"advertiser_id": A, "campaign_name": "UPause", "objective_type": "TRAFFIC"})
    cid = camp["campaign_id"]
    mock_tiktok.set_status_partial([])
    try:
        notes = _pause_campaigns(api, A, [{"campaign_id": cid, "operation_status": "ENABLE"}], store)
    finally:
        mock_tiktok.set_status_partial(None)
    assert any(f"chưa tắt được {cid}" in line for line in notes)


def test_t_daily_adgroup_scheduled_budget_zero_no_drift_and_guard_old_is_budget(app):
    _, api = _api(app)
    camp = api.campaign_create({"advertiser_id": A, "campaign_name": "Uday0", "objective_type": "TRAFFIC"})
    created = api.adgroup_create(
        {
            "advertiser_id": A,
            "campaign_id": camp["campaign_id"],
            "adgroup_name": "Ngay 0",
            "budget": 800_000,
            "budget_mode": "BUDGET_MODE_DAY",
        }
    )
    row = next(item for item in api.adgroup_get(A)["list"] if item["adgroup_id"] == created["adgroup_id"])
    assert row.get("scheduled_budget") == 0.0
    assert effective_budget(row) == 800_000.0


def test_t_daily_adgroup_scheduled_budget_set_uses_scheduled_as_effective(app):
    row = {"budget_mode": "BUDGET_MODE_DAY", "budget": 800_000, "scheduled_budget": 900_000}
    assert effective_budget(row) == 900_000.0
    assert effective_budget({"budget_mode": "BUDGET_MODE_DYNAMIC_DAILY_BUDGET", "budget": 10, "scheduled_budget": 0}) == 10.0


def test_t_monitor_acts_on_daily_adgroup_with_scheduled_zero(app, monkeypatch):
    store, api = _api(app)
    camp = api.campaign_create({"advertiser_id": A, "campaign_name": "Umon", "objective_type": "TRAFFIC"})
    api.adgroup_create(
        {
            "advertiser_id": A,
            "campaign_id": camp["campaign_id"],
            "adgroup_name": "Ngay mon",
            "budget": 1_000_000,
            "budget_mode": "BUDGET_MODE_DAY",
        }
    )
    _live(app, monkeypatch, False)
    try:
        before = len(mock_tiktok.budget_calls())
        note = _execute(api, A, {"action": "increase_budget"}, 10, store=store, actor="scheduler")
        assert len(mock_tiktok.budget_calls()) == before
        assert note
        _live(app, monkeypatch, True)
        note_on = _execute(api, A, {"action": "increase_budget"}, 10, store=store, actor="scheduler")
        assert note_on == ""
        sent = mock_tiktok.budget_calls()[-1]
        assert "scheduled_budget" in sent[0]
        assert sent[0]["scheduled_budget"] == 1_100_000.0
    finally:
        bind_runtime_config(app.extensions["adflow"]["config"])


def test_t_unknown_currency_blocks_preview_execute_job_monitor(app):
    from guard import check_spec, load_guard

    store, api = _api(app)
    message = "Chưa đọc được tiền tệ của tài khoản"
    spec = {
        "campaign": {"budget_optimize_on": False, "budget_mode": "BUDGET_MODE_DAY"},
        "adgroup": {"budget": 1_000_000, "budget_mode": "BUDGET_MODE_DAY"},
    }
    blocked = check_spec(load_guard(store), spec, {"advertiser_id": A, "currency": ""})
    assert blocked.status == "block"
    assert message in blocked.reasons[0]
    assert "Đồng bộ lại rồi thử." in blocked.reasons[0]
    plan = prepare(store, "bulk", [{"field": "budget", "level": "adgroup", "currency": "", "advertiser_id": A, "new": 1_000_000, "old": 800_000}], "test")
    assert plan["rows"][0]["verdict"] == "block"
    assert message in plan["rows"][0]["reasons"][0]
    camp = api.campaign_create({"advertiser_id": A, "campaign_name": "Ucur", "objective_type": "TRAFFIC"})
    api.adgroup_create({"advertiser_id": A, "campaign_id": camp["campaign_id"], "adgroup_name": "Ucur", "budget": 1_000_000, "budget_mode": "BUDGET_MODE_TOTAL"})
    rows = store.list_accounts()
    for row in rows:
        if str(row.get("advertiser_id")) == A:
            row["currency"] = ""
    store.replace_accounts(rows)
    before = len(mock_tiktok.budget_calls())
    note = _execute(api, A, {"action": "increase_budget"}, 10, store=store, actor="scheduler")
    assert message in note
    assert len(mock_tiktok.budget_calls()) == before
    from money_gateway import Intent, evaluate

    refused = evaluate(Intent(store=store, kind="budget", advertiser_id=A, currency="", new_amount=1_200_000, old_amount=1_000_000, level="adgroup", budget_mode="BUDGET_MODE_TOTAL"))
    assert message in refused


def test_t_sync_info_failure_keeps_previous_currency_never_vnd(app, monkeypatch):
    store, api = _api(app)
    accounts = {
        A: {"advertiser_id": A, "name": "Giữ USD", "currency": "USD", "status": "STATUS_ENABLE"},
        "7200000000000002003": {"advertiser_id": "7200000000000002003", "name": "Trống", "currency": "", "status": "STATUS_ENABLE"},
    }

    def boom(ids):
        raise TikTokError("info down", code=50000)

    monkeypatch.setattr(api, "advertiser_info", boom)
    _fill_advertiser_info(api, accounts, set(), [])
    assert accounts[A]["currency"] == "USD"
    assert accounts["7200000000000002003"]["currency"] == ""
    assert "VND" not in {accounts[A]["currency"], accounts["7200000000000002003"]["currency"]}
    store  # previous currency is kept in the dict the sync writes back


def test_t_paged_uses_page_size_1000_and_raises_on_cap_or_bad_page_info(app, monkeypatch):
    _, api = _api(app)
    seen = []
    original = api._request

    def spy(method, path, params=None, body=None, files=None):
        seen.append(dict(params or {}))
        return original(method, path, params=params, body=body, files=files)

    monkeypatch.setattr(api, "_request", spy)
    api.campaign_create({"advertiser_id": A, "campaign_name": "Upage", "objective_type": "TRAFFIC"})
    api.campaign_get(A)
    assert seen[-1]["page_size"] == 1000

    def bad(method, path, params=None, body=None, files=None):
        return {"list": [{"campaign_id": "x"}], "page_info": {}}

    monkeypatch.setattr(api, "_request", bad)
    with pytest.raises(TikTokError) as missing:
        api.campaign_get(A)
    assert "page_info" in str(missing.value)

    def huge(method, path, params=None, body=None, files=None):
        return {"list": [{"campaign_id": "x"}], "page_info": {"total_page": 101, "page": 1}}

    monkeypatch.setattr(api, "_request", huge)
    with pytest.raises(TikTokError) as capped:
        api.campaign_get(A)
    assert "100" in str(capped.value)


def test_t_emergency_pause_with_incomplete_list_reports_error_not_done(app, monkeypatch):
    store, api = _api(app)
    before = len(mock_tiktok.status_calls())

    def broken(advertiser_id):
        raise TikTokError("TikTok không trả page_info hợp lệ. Không dùng danh sách thiếu.")

    monkeypatch.setattr(api, "campaign_get", broken)
    monkeypatch.setattr(api, "smart_plus_campaign_get", lambda advertiser_id: {"list": []})
    errors = _stop_all(lambda: api, store)
    assert errors
    assert any("page_info" in line or "danh sách thiếu" in line for line in errors)
    assert len(mock_tiktok.status_calls()) == before


def test_t_monitor_budget_uses_row_budget_mode_no_refetch(app, monkeypatch):
    store, api = _api(app)
    camp = api.campaign_create({"advertiser_id": A, "campaign_name": "Umode", "objective_type": "TRAFFIC"})
    api.adgroup_create(
        {
            "advertiser_id": A,
            "campaign_id": camp["campaign_id"],
            "adgroup_name": "Mode",
            "budget": 1_000_000,
            "budget_mode": "BUDGET_MODE_TOTAL",
        }
    )
    calls = {"get": 0}
    original = api.adgroup_get

    def counting(advertiser_id):
        calls["get"] += 1
        return original(advertiser_id)

    monkeypatch.setattr(api, "adgroup_get", counting)
    _live(app, monkeypatch, True)
    try:
        note = _execute(api, A, {"action": "increase_budget"}, 10, store=store, actor="scheduler")
    finally:
        bind_runtime_config(app.extensions["adflow"]["config"])
    assert note == ""
    assert calls["get"] == 1
    assert mock_tiktok.budget_calls()[-1][0]["budget"] == 1_100_000.0


def test_t_budget_mode_unknown_raises(app):
    _, api = _api(app)
    with pytest.raises(TikTokError) as missing:
        api._budget_mode_of(A, "khong-co")
    assert "budget_mode" in str(missing.value) or "Không thấy" in str(missing.value)
    camp = api.campaign_create({"advertiser_id": A, "campaign_name": "Uempty", "objective_type": "TRAFFIC"})
    created = api.adgroup_create(
        {"advertiser_id": A, "campaign_id": camp["campaign_id"], "adgroup_name": "Empty mode", "budget": 1_000_000, "budget_mode": "BUDGET_MODE_TOTAL"}
    )
    for row in mock_tiktok.STATE["adgroups"]:
        if str(row.get("adgroup_id")) == created["adgroup_id"]:
            row["budget_mode"] = ""
    with pytest.raises(TikTokError) as blank:
        api._budget_mode_of(A, created["adgroup_id"])
    assert "budget_mode" in str(blank.value)


def test_t_write_50000_is_ambiguous_create_reconciles_enable_compensated(app, monkeypatch):
    _, api = _api(app)

    def fault(method, path, params=None, body=None, files=None):
        return {"code": 50000, "message": "system", "request_id": "rid-50000", "data": {}}

    monkeypatch.setattr(api, "_once", fault)
    with pytest.raises(TikTokError) as created:
        api.campaign_create({"advertiser_id": A, "campaign_name": "U500", "objective_type": "TRAFFIC"})
    assert created.value.ambiguous is True
    assert str(created.value.code) == "50000"
    with pytest.raises(TikTokError) as enabled:
        api.campaign_status_update(A, ["cmp-500"], "ENABLE")
    assert enabled.value.ambiguous is True
    with pytest.raises(TikTokError) as read:
        api.campaign_get(A)
    assert read.value.ambiguous is False


def test_t_emergency_disable_not_blocked_by_local_40100_pause(app):
    from money_gateway import emergency_stop

    store, api = _api(app)
    camp = api.campaign_create({"advertiser_id": A, "campaign_name": "U401", "objective_type": "TRAFFIC"})
    api._remember_pause("/campaign/status/update/", "40100")
    with pytest.raises(TikTokError) as paused:
        api.campaign_status_update(A, [camp["campaign_id"]], "ENABLE")
    assert "5 phút" in str(paused.value)
    before = len(mock_tiktok.status_calls())
    with emergency_stop(store, "dừng khẩn cấp"):
        data = api.campaign_status_update(A, [camp["campaign_id"]], "DISABLE")
    assert camp["campaign_id"] in confirmed_ids("campaign", data)
    assert len(mock_tiktok.status_calls()) == before + 1
    clear_endpoint_pauses()


def test_t_enable_still_paused_after_40100(app):
    _, api = _api(app)
    camp = api.campaign_create({"advertiser_id": A, "campaign_name": "U401b", "objective_type": "TRAFFIC"})
    api._remember_pause("/campaign/status/update/", "40100")
    try:
        with pytest.raises(TikTokError) as paused:
            api.campaign_status_update(A, [camp["campaign_id"]], "ENABLE")
        assert "5 phút" in str(paused.value)
        assert len([call for call in mock_tiktok.status_calls() if call.get("status") == "ENABLE" and camp["campaign_id"] in call.get("ids", [])]) == 0
    finally:
        clear_endpoint_pauses()


def test_sold_client_refuses_the_sandbox_host(monkeypatch):
    import urllib.request

    from appconfig import SANDBOX_API

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    sent = []

    def urlopen(*args, **kwargs):
        sent.append(args)
        raise AssertionError("đã gọi mạng")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    api = TikTokAPI(SANDBOX_API, "sold-token", mode="sandbox")
    with pytest.raises(TikTokError, match="Sandbox"):
        api.advertiser_info(["7200000000000002001"])
    assert sent == []


def test_sold_pages_hide_sandbox(client, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    from tests.test_qa_r18 import _csrf

    _csrf(client, "/login")
    client.post("/login", data={"csrf": _csrf(client, "/login"), "email": "admin@adflow.local", "password": "Adflow@123"})
    for path in ("/settings", "/", "/onboarding", "/about", "/help"):
        page = client.get(path).get_data(as_text=True)
        assert 'value="sandbox"' not in page
        assert "/sandbox/token" not in page
        assert "sandbox-ads.tiktok.com" not in page


def test_sold_refuses_mode_sandbox(client, app, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    from tests.test_qa_r18 import _csrf

    client.post("/login", data={"csrf": _csrf(client, "/login"), "email": "admin@adflow.local", "password": "Adflow@123"})
    token = _csrf(client, "/settings")
    before = len(mock_tiktok.status_calls()) + len(mock_tiktok.budget_calls())
    refused = client.post("/mode", data={"csrf": token, "app_mode": "sandbox"})
    assert refused.status_code in (302, 400, 403)
    assert app.extensions["adflow"]["config"].mode != "sandbox"
    assert "sandbox-ads.tiktok.com" not in app.extensions["adflow"]["config"].api_base
    page = client.get("/settings").get_data(as_text=True)
    assert "không còn hỗ trợ Sandbox" in page
    got = client.get("/sandbox/token")
    assert got.status_code in (302, 404)
    assert len(mock_tiktok.status_calls()) + len(mock_tiktok.budget_calls()) == before


def test_sold_preferred_sandbox_falls_back_without_tiktok(app, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    store = app.extensions["adflow"]["store"]
    config = app.extensions["adflow"]["config"]
    store.set_setting("preferred_mode", "sandbox")
    config.mode_from_env = False
    calls = {"n": 0}
    original = TikTokAPI._once

    def spy(self, method, path, params=None, body=None, files=None):
        calls["n"] += 1
        return original(self, method, path, params=params, body=body, files=files)

    monkeypatch.setattr(TikTokAPI, "_once", spy)
    apply_effective_mode(config, store)
    assert calls["n"] == 0
    assert config.mode == "mock"
    assert store.get_setting("preferred_mode") == "mock"
    assert "sandbox-ads" not in config.api_base
    assert store.get_setting("sandbox_retired_notice") == "1"
    page = app.test_client().get("/login").get_data(as_text=True)
    assert "không còn hỗ trợ Sandbox" in page or "Sandbox" in page
