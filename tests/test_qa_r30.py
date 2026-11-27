"""Sandbox thật: 40002 already in progress, request_id ổn định, 40100 và get chậm sau DELETE."""

import copy

import pytest

import builder
from bulk import _deleted, _stamp_bodies
from tests.test_qa_r18 import _spec
from tests.test_qa_r25 import A, _api
from tiktok_api import TikTokAPI, TikTokError, note_status_write, operation_status_of

IN_PROGRESS = (
    "A request is already in progress. Wait 10 seconds, then check your campaign list "
    "to ensure the new campaign, ad group, or ad was created."
)


def _raise_in_progress(body):
    raise TikTokError(IN_PROGRESS, code=40002, in_progress=True, ambiguous=True)


def test_request_id_ignores_name_and_survives_the_stored_version(app):
    spec = _spec("R30")
    key = f"ver-r30:{A}:0"
    first = builder.payloads(A, spec, run_key=key)
    renamed = copy.deepcopy(spec)
    renamed["campaign"]["campaign_name"] = "R30-doi-ten"
    renamed["adgroup"]["adgroup_name"] = "Nhom khac"
    second = builder.payloads(A, renamed, run_key=key)
    assert first["campaign"]["request_id"] == second["campaign"]["request_id"]
    assert first["adgroup"]["request_id"] == second["adgroup"]["request_id"]
    assert first["ad"]["request_id"] == second["ad"]["request_id"]
    store = app.extensions["adflow"]["store"]
    job_id = store.create_job("R30", spec, [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version="ver-r30")
    version = store.get_setting(f"job_version:{job_id}")
    restarted = builder.payloads(A, spec, run_key=f"{version}:{A}:0")
    assert restarted["campaign"]["request_id"] == first["campaign"]["request_id"]


def test_in_progress_adopts_campaign_adgroup_and_ad_without_a_second_create(app, monkeypatch):
    monkeypatch.setenv("ADFLOW_IN_PROGRESS_WAIT", "0")
    store = app.extensions["adflow"]["store"]
    api = _api(app, store)
    spec = _spec("R30IN")
    spec["ad"]["operation_status"] = "ENABLE"
    spec["ad"]["image_id"] = "img-r30"
    version = "r30-in"
    bodies = _stamp_bodies(builder.payloads(A, spec, run_key=f"{version}:{A}:0"), version, A, 0)
    camp = api.campaign_create(bodies["campaign"])
    group_body = dict(bodies["adgroup"])
    group_body["campaign_id"] = camp["campaign_id"]
    group = api.adgroup_create(group_body)
    ad_body = dict(bodies["ad"])
    ad_body["adgroup_id"] = group["adgroup_id"]
    api.ad_create(ad_body)
    seen: list[str] = []

    def blocked(self, body):
        seen.append(str(body.get("request_id") or ""))
        _raise_in_progress(body)

    monkeypatch.setattr(TikTokAPI, "campaign_create", blocked)
    monkeypatch.setattr(TikTokAPI, "adgroup_create", blocked)
    monkeypatch.setattr(TikTokAPI, "ad_create", blocked)
    job_id = store.create_job("R30IN", spec, [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version=version)
    assert store.acquire_launch_claim(version, A, job_id) == "owned"
    # Mỗi lần tạo đều hỏi cổng. Lượt này đã được xác nhận; thiếu snapshot thì warn 200.000 bị chặn trước khi nhận object có sẵn.
    app.extensions["adflow"]["jobs"]._remember_guard(job_id, spec, store.get_job(job_id)["items"])
    result = app.extensions["adflow"]["jobs"].runner.call(
        store.get_job(job_id)["items"][0],
        spec,
        launch_version=version,
        owner_job_id=job_id,
    )
    assert result.get("ok") is True, result
    assert result["created"]["campaign_id"] == camp["campaign_id"]
    assert result["created"]["adgroup_id"] == group["adgroup_id"]
    assert seen == [
        bodies["campaign"]["request_id"],
        bodies["adgroup"]["request_id"],
        bodies["ad"]["request_id"],
    ]
    camps = [row for row in api.campaign_get(A).get("list") or [] if row.get("campaign_name") == bodies["campaign"]["campaign_name"]]
    assert len(camps) == 1


def test_in_progress_without_a_row_stays_pending_and_does_not_create_again(app, monkeypatch):
    monkeypatch.setenv("ADFLOW_IN_PROGRESS_WAIT", "0")
    store = app.extensions["adflow"]["store"]
    calls: list[str] = []

    def blocked(self, body):
        calls.append(str(body.get("request_id") or ""))
        _raise_in_progress(body)

    monkeypatch.setattr(TikTokAPI, "campaign_create", blocked)
    spec = _spec("R30MISS")
    job_id = store.create_job("R30MISS", spec, [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version="r30-miss")
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    job = store.get_job(job_id)
    assert job["status"] == "stopped"
    assert job["items"][0]["status"] == "pending"
    assert "không tạo thêm" in (job["items"][0].get("error") or "")
    assert len(calls) == 1
    assert store.get_launch_claim("r30-miss", A)["status"] == "unknown"


def test_sandbox_defaults_to_one_request_per_second(monkeypatch):
    monkeypatch.setenv("ADFLOW_MODE", "sandbox")
    monkeypatch.delenv("ADFLOW_QPS", raising=False)
    from appconfig import bind_runtime_config

    bind_runtime_config(None)
    from tiktok_api import _qps_limit

    assert _qps_limit() == 1.0


def test_qps_40100_pauses_the_endpoint_and_keeps_request_id(app, monkeypatch):
    """40100 là giới hạn app, không retry dồn. Sau khi hết cờ, cùng request_id chỉ tạo một campaign."""
    from tiktok_api import clear_endpoint_pauses

    monkeypatch.setenv("ADFLOW_QPS_BACKOFF", "0")
    store = app.extensions["adflow"]["store"]
    api = _api(app, store)
    body = {
        "advertiser_id": A,
        "campaign_name": "R30QPS",
        "objective_type": "TRAFFIC",
        "budget_mode": "BUDGET_MODE_INFINITE",
        "operation_status": "DISABLE",
        "request_id": "7300000000000004242",
    }
    with pytest.raises(TikTokError) as first:
        api.campaign_create(body)
    assert str(first.value.code) == "40100"
    with pytest.raises(TikTokError) as paused:
        api.campaign_create(body)
    assert "5 phút" in str(paused.value)
    clear_endpoint_pauses()
    created = api.campaign_create(body)
    rows = [row for row in api.campaign_get(A).get("list") or [] if row.get("campaign_name") == "R30QPS"]
    assert len(rows) == 1
    assert rows[0]["campaign_id"] == created["campaign_id"]
    assert rows[0]["request_id"] == "7300000000000004242"


def test_status_get_lags_about_a_minute_after_delete(app):
    note_status_write("campaign", ["CAM-LAG"], "DELETE")
    stale = {"campaign_id": "CAM-LAG", "operation_status": "DISABLE", "secondary_status": None}
    assert operation_status_of(stale) == "DELETE"
    assert _deleted(stale)
    note_status_write("adgroup", ["ADG-LAG"], "ENABLE")
    assert operation_status_of({"adgroup_id": "ADG-LAG", "campaign_id": "CAM", "operation_status": "DISABLE"}) == "DISABLE"
    store = app.extensions["adflow"]["store"]
    api = _api(app, store)
    created = api.campaign_create(
        {"advertiser_id": A, "campaign_name": "R30DEL", "objective_type": "TRAFFIC", "operation_status": "DISABLE", "request_id": "r30-del"}
    )
    api.campaign_status_update(A, [created["campaign_id"]], "DELETE")
    assert operation_status_of({"campaign_id": created["campaign_id"], "operation_status": "DISABLE"}) == "DELETE"
