"""Hồi quy bản đồ đường tiền: cổng phải chạy trước từng lệnh gửi.

Các test đi qua HTTP hoặc job đã xếp hàng, bám hành vi (không gửi / không waive warn),
không phụ thuộc tên hàm nội bộ. Chạy mock + loopback. Chế độ hiệu lực = live chỉ để
công tắc allow_live_bulk_writes có tác dụng; api_base giữ 127.0.0.1.
"""

import json

import mock_tiktok
from appconfig import bind_runtime_config
from tests.test_adflow import _wait_job
from tests.test_m2_bulk_edit import _api, _campaign, _preview, _plans, _refresh
from tests.test_n62_r62 import A, _draft
from tests.test_qa_r18 import _csrf
from tiktok_api import TikTokAPI



def _live_switch(app, monkeypatch, enabled: bool):
    store = app.extensions["adflow"]["store"]
    store.set_setting("allow_live_bulk_writes", "1" if enabled else "0")
    bind_runtime_config(None)
    monkeypatch.setenv("ADFLOW_MODE", "live")
    return store


def _restore_mode(app):
    bind_runtime_config(app.extensions["adflow"]["config"])


def test_switching_off_after_campaign_create_does_not_create_later_levels(client, app, monkeypatch):
    """N-66-01: tắt công tắc sau campaign_create thì không được gửi adgroup/ad."""
    store = app.extensions["adflow"]["store"]
    token = _draft(client, store, "MAP6601")
    dry = client.post(
        "/bulk",
        data={"csrf": token, "dry_run": "1", "enabled": A, "job_name": "map6601"},
        follow_redirects=False,
    )
    assert dry.status_code == 302
    dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    _wait_job(client, dry_id)

    sent = []
    real_campaign = TikTokAPI.campaign_create
    real_adgroup = TikTokAPI.adgroup_create
    real_ad = TikTokAPI.ad_create

    def campaign_create(self, body):
        result = real_campaign(self, body)
        sent.append("campaign")
        store.set_setting("allow_live_bulk_writes", "0")
        return result

    def adgroup_create(self, body):
        sent.append("adgroup")
        return real_adgroup(self, body)

    def ad_create(self, body):
        sent.append("ad")
        return real_ad(self, body)

    monkeypatch.setattr(TikTokAPI, "campaign_create", campaign_create)
    monkeypatch.setattr(TikTokAPI, "adgroup_create", adgroup_create)
    monkeypatch.setattr(TikTokAPI, "ad_create", ad_create)

    _live_switch(app, monkeypatch, True)
    try:
        real = client.post(
            f"/jobs/{dry_id}/run-real",
            data={"csrf": token, "guard_confirm": "1"},
            follow_redirects=False,
        )
        assert real.status_code == 302
        job_id = int(real.headers["Location"].rstrip("/").split("/")[-1])
        job = _wait_job(client, job_id)
        assert "campaign" in sent
        assert "adgroup" not in sent
        assert "ad" not in sent
        item = job["items"][0]
        assert item["status"] != "success"
        assert "tài khoản thật" in (item.get("error") or "")
    finally:
        _restore_mode(app)


def test_bulk_edit_execute_without_second_confirm_does_not_waive_a_new_warning(client, app, monkeypatch):
    """N-66-02: warn mới sau preview, form không xác nhận lần 2, không được gửi."""
    store, api = _api(app)
    object_id = _campaign(api, A, "MAP6602", budget=1_000_000, budget_mode="BUDGET_MODE_TOTAL")
    _refresh(client)
    token = _csrf(client, "/campaigns")
    preview = _preview(client, token, "campaign", [f"{A}:{object_id}"], "budget", budget_op="inc_pct", budget_value="10")
    assert preview.status_code == 200
    assert 'name="second_confirm"' not in preview.get_data(as_text=True)
    plan = _plans(store)[0]
    assert int(plan["needs_second_confirm"] or 0) == 0
    store.set_setting(
        "budget_minimums",
        json.dumps(
            {
                "campaign_daily": {"USD": 50, "GBP": 50, "EUR": 50, "VND": 2_000_000},
                "adgroup_daily": {"USD": 20, "GBP": 20, "EUR": 20, "VND": 200_000},
            }
        ),
    )
    before = len(mock_tiktok.campaign_budget_calls())
    _live_switch(app, monkeypatch, True)
    try:
        response = client.post(
            "/campaigns/bulk/execute",
            data={"csrf": token, "plan_id": plan["plan_id"], "digest": plan["digest"], "second_confirm": "0"},
        )
        assert response.status_code != 302
        assert "xác nhận" in response.get_data(as_text=True).lower() or response.status_code in (400, 409)
        assert len(mock_tiktok.campaign_budget_calls()) == before
        assert store.get_plan(plan["plan_id"])["used_at"] in (None, "")
    finally:
        _restore_mode(app)


def test_ai_auto_pause_respects_the_live_switch(client, app, monkeypatch):
    """N-66-03: luật monitor/AI tự pause không được DISABLE khi công tắc tắt."""
    store, api = _api(app)
    campaign_id = _campaign(api, A, "MAP6603")
    token = _csrf(client, "/ai")
    added = client.post(
        "/ai",
        data={
            "csrf": token,
            "action": "rule",
            "name": "map-pause",
            "metric": "cpa",
            "threshold": "-1",
            "rule_action": "pause_campaign",
            "rule_mode": "full_auto",
            "advertiser_id": A,
        },
        follow_redirects=True,
    )
    assert added.status_code == 200
    _live_switch(app, monkeypatch, False)
    try:
        before = len(mock_tiktok.status_calls())
        client.post("/ai", data={"csrf": token, "action": "run", "guard_confirm": "1"}, follow_redirects=True)
        rows = {str(row.get("campaign_id")): row for row in (api.campaign_get(A).get("list") or [])}
        assert rows[str(campaign_id)]["operation_status"] != "DISABLE"
        assert len(mock_tiktok.status_calls()) == before
    finally:
        _restore_mode(app)


def test_ai_approve_pause_respects_the_live_switch(client, app, monkeypatch):
    """N-66-03: duyệt tay một lệnh pause trên /ai cũng phải tôn trọng công tắc."""
    store, api = _api(app)
    campaign_id = _campaign(api, A, "MAP6603B")
    token = _csrf(client, "/ai")
    client.post(
        "/ai",
        data={
            "csrf": token,
            "action": "rule",
            "name": "map-ask-pause",
            "metric": "cpa",
            "threshold": "-1",
            "rule_action": "pause_campaign",
            "rule_mode": "ask",
            "advertiser_id": A,
        },
        follow_redirects=True,
    )
    client.post("/ai", data={"csrf": token, "action": "run", "guard_confirm": "1"}, follow_redirects=True)
    pending = [row for row in store.list_actions() if row["status"] == "pending"]
    assert pending, "phải có hành động chờ duyệt"
    action_id = pending[0]["id"]
    _live_switch(app, monkeypatch, False)
    try:
        before = len(mock_tiktok.status_calls())
        client.post(
            f"/ai/actions/{action_id}/approve",
            data={"csrf": token},
            follow_redirects=True,
        )
        rows = {str(row.get("campaign_id")): row for row in (api.campaign_get(A).get("list") or [])}
        assert rows[str(campaign_id)]["operation_status"] != "DISABLE"
        assert len(mock_tiktok.status_calls()) == before
    finally:
        _restore_mode(app)


def test_job_campaign_delete_respects_the_live_switch(client, app, monkeypatch):
    """Xoá chiến dịch của job không nằm trong allow-list dừng khẩn cấp; công tắc tắt phải chặn."""
    store, api = _api(app)
    campaign_id = _campaign(api, A, "MAP-DEL")
    spec = {"campaign": {"campaign_name": "MAP-DEL", "operation_status": "ENABLE"}, "adgroup": {}, "ad": {}}
    job_id = store.create_job(
        "MAP-DEL",
        spec,
        [{"advertiser_id": A, "overrides": {}}],
        False,
    )
    job = store.get_job(job_id)
    store.update_item(
        job["items"][0]["id"],
        "success",
        result={"created": {"campaign_id": campaign_id, "adgroup_id": "", "ad_ids": []}},
    )
    token = _csrf(client, f"/jobs/{job_id}")
    _live_switch(app, monkeypatch, False)
    try:
        before = len(mock_tiktok.status_calls())
        response = client.post(
            f"/jobs/{job_id}/campaigns/delete",
            data={"csrf": token, "advertiser_id": A, "campaign_id": campaign_id, "irreversible": "1"},
            follow_redirects=True,
        )
        assert "tài khoản thật" in response.get_data(as_text=True) or response.status_code in (403, 400)
        assert len(mock_tiktok.status_calls()) == before
        rows = {str(row.get("campaign_id")): row for row in (api.campaign_get(A).get("list") or [])}
        assert str(campaign_id) in rows
        assert rows[str(campaign_id)].get("operation_status") != "DELETE"
    finally:
        _restore_mode(app)


def test_emergency_stop_still_pauses_when_the_switch_is_off(client, app, monkeypatch):
    """Allow-list: dừng khẩn cấp do user bấm trên /ai vẫn được DISABLE khi công tắc tắt."""
    store, api = _api(app)
    campaign_id = _campaign(api, A, "MAP-STOP")
    token = _csrf(client, "/ai")
    _live_switch(app, monkeypatch, False)
    try:
        response = client.post(
            "/ai",
            data={"csrf": token, "action": "emergency", "enabled": "1"},
            follow_redirects=True,
        )
        assert response.status_code == 200
        rows = {str(row.get("campaign_id")): row for row in (api.campaign_get(A).get("list") or [])}
        assert rows[str(campaign_id)]["operation_status"] == "DISABLE"
        assert store.get_setting("launch_halt") == "1"
    finally:
        store.set_setting("launch_halt", "0")
        store.set_setting("monitor_emergency", "0")
        _restore_mode(app)
