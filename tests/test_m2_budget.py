"""Monitor chọn đúng mảng ngân sách: lifetime dùng budget, daily dùng scheduled_budget."""

import mock_tiktok
from app import _execute
from tiktok_api import TikTokAPI

A = "7200000000000002001"


def test_monitor_sends_budget_for_lifetime_and_scheduled_budget_for_daily(app):
    store = app.extensions["adflow"]["store"]
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token(), mode="mock")
    camp = api.campaign_create({"advertiser_id": A, "campaign_name": "M2MON", "objective_type": "TRAFFIC"})
    api.adgroup_create(
        {
            "advertiser_id": A,
            "campaign_id": camp["campaign_id"],
            "adgroup_name": "Doi",
            "budget": 1_000_000,
            "budget_mode": "BUDGET_MODE_TOTAL",
        }
    )
    api.adgroup_create(
        {
            "advertiser_id": A,
            "campaign_id": camp["campaign_id"],
            "adgroup_name": "Ngay",
            "budget": 2_000_000,
            "budget_mode": "BUDGET_MODE_DAY",
        }
    )
    note = _execute(api, A, {"action": "increase_budget"}, 10, store=store, actor="scheduler")
    assert note == ""
    sent = mock_tiktok.budget_calls()
    lifetime = next(call for call in sent if call and "budget" in call[0])
    daily = next(call for call in sent if call and "scheduled_budget" in call[0])
    assert lifetime[0]["budget"] == 1_100_000
    assert daily[0]["scheduled_budget"] == 2_200_000
    assert "budget" not in daily[0]
