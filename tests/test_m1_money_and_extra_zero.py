"""Tiền không hiện dạng khoa học, và cảnh báo thừa số 0."""

import mock_tiktok
from app import _execute
from guard import check_budget, check_spec, load_guard
from moneyfmt import money
from tests.test_qa_r18 import _csrf, _spec
from tiktok_api import TikTokAPI

A = "7200000000000002001"


def test_money_format_and_pages_do_not_use_scientific_notation(client, app):
    assert money(60_000_000, "VND") == "60.000.000 VND"
    assert money(2000, "USD") == "2,000.00 USD"
    assert money(2000, "EUR") == "2,000.00 EUR"
    assert money(2000, "GBP") == "2,000.00 GBP"
    config = load_guard(None)
    blocked = check_budget(config, "adgroup", "VND", 60_000_000)
    assert blocked.status == "block"
    assert "60.000.000 VND" in blocked.reasons[0]
    assert "e+" not in blocked.reasons[0]
    store = app.extensions["adflow"]["store"]
    store.log_change(
        actor="scheduler",
        source="monitor",
        mode="mock",
        advertiser_id=A,
        level="adgroup",
        field="budget",
        old_value="6000000",
        new_value="60000000",
        outcome="blocked",
        guard_status="block",
        guard_reasons=blocked.reasons[0],
    )
    pages = [
        client.get("/changes"),
        client.get("/campaigns"),
        client.get("/settings"),
        client.get("/ai"),
    ]
    for page in pages:
        assert "e+0" not in page.get_data(as_text=True).lower()
    html = client.get("/changes").get_data(as_text=True)
    assert "60.000.000 VND" in html
    import csv as csvlib
    import io

    table = list(csvlib.reader(io.StringIO(client.get("/changes?export=csv").get_data(as_text=True))))
    header = table[0]
    values = dict(zip(header, table[1]))
    assert values["new_value"] == "60000000"
    assert values["old_value"] == "6000000"


def test_extra_zero_warns_beside_the_five_times_rule_and_max_still_blocks():
    config = load_guard(None)
    ten = check_budget(config, "adgroup", "VND", 10_000_000, old=1_000_000)
    assert ten.status == "warn"
    assert any("thừa số 0" in item for item in ten.reasons)
    assert any("gấp 5" in item for item in ten.reasons)
    assert any("gấp 10" in item for item in ten.reasons)
    hundred = check_budget(config, "adgroup", "VND", 50_000_000, old=500_000)
    assert hundred.status == "warn"
    assert any("gấp 100" in item for item in hundred.reasons)
    only_five = check_budget(config, "adgroup", "VND", 6_000_000, old=1_000_000)
    assert only_five.status == "warn"
    assert not any("thừa số 0" in item for item in only_five.reasons)
    peers = check_budget(config, "adgroup", "VND", 10_000_000, peers=(1_000_000, 1_000_000))
    assert any("thừa số 0" in item for item in peers.reasons)
    fresh = _spec("ZERO")
    fresh["campaign"]["budget"] = 10_000_000
    created = check_spec(config, fresh, {"currency": "VND"})
    assert created.status == "warn"
    assert any("thừa số 0" in item for item in created.reasons)
    small = _spec("SMALL")
    small["campaign"]["budget"] = 5_000_000
    assert check_spec(config, small, {"currency": "VND"}).status == "ok"
    assert check_budget(config, "adgroup", "VND", 60_000_000, old=6_000_000).status == "block"


def test_monitor_and_bulk_require_confirm_for_an_extra_zero(client, app):
    store = app.extensions["adflow"]["store"]
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token(), mode="mock")
    camp = api.campaign_create(
        {
            "advertiser_id": A,
            "campaign_name": "ZERO",
            "objective_type": "TRAFFIC",
            "budget": 1_000_000,
            "budget_mode": "BUDGET_MODE_TOTAL",
            "budget_optimize_on": True,
            "operation_status": "ENABLE",
        }
    )
    api.adgroup_create(
        {
            "advertiser_id": A,
            "campaign_id": camp["campaign_id"],
            "adgroup_name": "Nhom",
            "budget": 1_000_000,
            "budget_mode": "BUDGET_MODE_TOTAL",
        }
    )
    before = len(mock_tiktok.budget_calls())
    note = _execute(api, A, {"action": "increase_budget"}, 900, store=store, actor="scheduler")
    assert "thừa số 0" in note
    assert len(mock_tiktok.budget_calls()) == before
    client.get("/campaigns?refresh=1")
    token = _csrf(client, "/campaigns")
    preview = client.post(
        "/campaigns/bulk/preview",
        data={
            "csrf": token,
            "level": "campaign",
            "action": "budget",
            "budget_op": "set",
            "budget_value": "10000000",
            "items": [f"{A}:{camp['campaign_id']}"],
        },
    )
    page = preview.get_data(as_text=True)
    assert "thừa số 0" in page
    assert "e+0" not in page.lower()
    assert 'name="second_confirm"' in page
