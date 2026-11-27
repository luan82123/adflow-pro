"""QL-30: nhập USD quy đổi VND/GBP/EUR. Tiền: quét đủ tiền tệ, làm tròn xuống, bất biến «số xem trước == số gửi»."""

import json
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

import builder
import fx
import mock_tiktok
from tests.test_qa_r18 import _csrf
from tiktok_api import TikTokAPI

VND_ACC = "7200000000000002001"
USD_ACC = "7200000000000002010"
GBP_ACC = "7200000000000002011"
EUR_ACC = "7200000000000002012"
RATES = {"VND": "25400", "GBP": "0.79", "EUR": "0.92"}


def _store_api(app):
    store = app.extensions["adflow"]["store"]
    config = app.extensions["adflow"]["config"]
    return store, TikTokAPI(config.api_base, store.read_token(), mode="mock")


def _set_rates(store, rates=RATES, created_at=None):
    version = store.add_fx_rates(json.dumps(rates), "admin@test")
    if created_at:
        store._write("UPDATE fx_rates SET created_at = ? WHERE version = ?", (created_at, version))
    return version


def _ago(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")


def _closure(app, name):
    view = app.view_functions["template_edit"]
    for cell in view.__closure__ or ():
        try:
            value = cell.cell_contents
        except ValueError:
            continue
        if callable(value) and getattr(value, "__name__", "") == name:
            return value
    # feature_required bọc view: tìm trong __wrapped__
    inner = getattr(view, "__wrapped__", None)
    for cell in (getattr(inner, "__closure__", None) or ()):
        value = cell.cell_contents
        if callable(value) and getattr(value, "__name__", "") == name:
            return value
    raise AssertionError(f"không thấy {name}")


# ---------------- thuần ----------------

@pytest.mark.parametrize(
    "text,expected",
    [
        ("50", Decimal("50")),
        ("99.999", Decimal("99.999")),
        ("0.79", Decimal("0.79")),
        ("0,79", Decimal("0.79")),
        ("1,500", Decimal("1.5")),
        ("1.234,5", Decimal("1234.5")),
        ("1,234.5", Decimal("1234.5")),
        ("1.234.567", Decimal("1234567")),
        ("", None),
        ("abc", None),
        ("nan", None),
        ("inf", None),
        ("-5", None),
        (None, None),
    ],
)
def test_parse_decimal_usd_style_dot_is_decimal(text, expected):
    """Giống hộp nhập phía trình duyệt và bulkedit.parse_amount(…, 'USD')."""
    assert fx.parse_decimal(text) == expected


@pytest.mark.parametrize(
    "text,expected",
    [
        ("25400", Decimal("25400")),
        ("25.400", Decimal("25400")),
        ("25,400", Decimal("25400")),
        ("25.400,5", Decimal("25400.5")),
        ("25,400.5", Decimal("25400.5")),
        ("0.790", Decimal("0.790")),
    ],
)
def test_parse_decimal_vnd_rate_accepts_thousands_dot(text, expected):
    assert fx.parse_decimal(text, thousands_dot=True) == expected


def test_client_and_server_read_usd_the_same_way():
    """Lỗi bắt được khi viết test: «99.999» không được thành 99.999 USD."""
    import bulkedit

    for text in ("99.999", "1,5", "1.234,56", "12.5", "100"):
        assert float(fx.parse_decimal(text)) == pytest.approx(bulkedit.parse_amount(text, "USD"), abs=0.01), text


@pytest.mark.parametrize(
    "usd,cur,rate,expected",
    [
        ("50", "VND", "25400", Decimal("1270000")),
        ("0.01", "VND", "25400", Decimal("254")),
        ("33.33", "VND", "25432.7", Decimal("847671")),
        ("1.999", "VND", "1", Decimal("1")),
        ("50", "GBP", "0.79", Decimal("39.50")),
        ("12.345", "GBP", "0.79", Decimal("9.75")),
        ("1", "GBP", "0.7999", Decimal("0.79")),
        ("10", "EUR", "0.925", Decimal("9.25")),
        ("0.015", "EUR", "0.92", Decimal("0.01")),
        ("100000000", "VND", "50000", Decimal("5000000000000")),
        ("49.999", "USD", None, Decimal("49.99")),
    ],
)
def test_convert_rounds_down_to_tiktok_precision(usd, cur, rate, expected):
    row = {"version": 1, "rates": {"VND": Decimal("25400"), "GBP": Decimal("0.79"), "EUR": Decimal("0.92")}}
    if rate:
        row["rates"][cur] = Decimal(rate)
    got = fx.convert(Decimal(usd), cur, row)
    assert got == expected
    assert got <= Decimal(usd) * (row["rates"].get(cur) or 1), "không bao giờ vượt ý định USD"


def test_freshness_windows(app):
    store, _ = _store_api(app)
    assert fx.freshness(fx.load_rates(store)) == "missing"
    _set_rates(store, created_at=_ago(1))
    assert fx.freshness(fx.load_rates(store)) == "ok"
    _set_rates(store, created_at=_ago(8))
    assert fx.freshness(fx.load_rates(store)) == "warn"
    _set_rates(store, created_at=_ago(31))
    row = fx.load_rates(store)
    assert fx.freshness(row) == "block"
    assert fx.usable(row)[0] is False


def test_save_rates_needs_second_confirm_out_of_band_and_rejects_bad(app):
    store, _ = _store_api(app)
    saved, errors, odd = fx.save_rates(store, {"VND": "254000", "GBP": "0.79", "EUR": "0.92"}, "a@b")
    assert saved is None and errors and odd
    saved, errors, _ = fx.save_rates(store, {"VND": "254000", "GBP": "0.79", "EUR": "0.92"}, "a@b", confirmed=True)
    assert saved and saved["rates"]["VND"] == Decimal("254000")
    for bad in ("0", "-1", "nan", "abc", ""):
        saved, errors, _ = fx.save_rates(store, {"VND": bad, "GBP": "0.79", "EUR": "0.92"}, "a@b", confirmed=True)
        assert saved is None and errors
    assert any(row["action"] == "fx_rates" for row in store.recent_audit(20))


def test_rates_are_append_only_with_history(app):
    store, _ = _store_api(app)
    v1 = _set_rates(store)
    v2 = _set_rates(store, {"VND": "26000", "GBP": "0.8", "EUR": "0.93"})
    assert v2 > v1
    assert [row["version"] for row in store.list_fx_rates()][:2] == [v2, v1]
    assert fx.load_rates(store)["rates"]["VND"] == Decimal("26000")


# ---------------- Cài đặt ----------------

def test_settings_saves_rates_admin_only(client, app):
    store, _ = _store_api(app)
    token = _csrf(client, "/settings")
    resp = client.post("/settings", data={"csrf": token, "action": "fx_rates", "fx_VND": "25.400", "fx_GBP": "0,79", "fx_EUR": "0.92"})
    assert resp.status_code in (302, 303)
    row = fx.load_rates(store)
    assert row and row["rates"]["VND"] == Decimal("25400") and row["rates"]["GBP"] == Decimal("0.79")
    page = client.get("/settings").get_data(as_text=True)
    assert 'id="fx-rates"' in page and "Cập nhật bởi" in page and "(UTC+7)" in page
    store._write("UPDATE users SET role = 'member'")
    denied = client.post("/settings", data={"csrf": token, "action": "fx_rates", "fx_VND": "1", "fx_GBP": "1", "fx_EUR": "1"})
    assert denied.status_code == 403
    assert fx.load_rates(store)["rates"]["VND"] == Decimal("25400")


def test_settings_out_of_band_rate_is_held_until_confirmed(client, app):
    store, _ = _store_api(app)
    token = _csrf(client, "/settings")
    client.post("/settings", data={"csrf": token, "action": "fx_rates", "fx_VND": "2540", "fx_GBP": "0.79", "fx_EUR": "0.92"})
    assert fx.load_rates(store) is None
    page = client.get("/settings").get_data(as_text=True)
    assert 'name="fx_confirm"' in page
    client.post("/settings", data={"csrf": token, "action": "fx_rates", "fx_VND": "2540", "fx_GBP": "0.79", "fx_EUR": "0.92", "fx_confirm": "1"})
    assert fx.load_rates(store)["rates"]["VND"] == Decimal("2540")


# ---------------- Mẫu «Nhập theo USD» ----------------

def test_usd_template_converts_server_side_and_ignores_client_numbers(app):
    store, _ = _store_api(app)
    _set_rates(store)
    data = {"budgets": {"VND": 999999999, "USD": 1, "GBP": 1, "EUR": 1}}
    errors = fx.apply_usd_budget(data, store, "50")
    assert not errors
    assert data["budgets"] == {"VND": 1270000.0, "USD": 50.0, "GBP": 39.5, "EUR": 46.0}
    assert data["budget_source"]["rounding"] == "down" and data["budget_source"]["usd"] == "50.00"


def test_usd_template_refuses_stale_or_missing_rate_and_keeps_numbers(app):
    store, _ = _store_api(app)
    data = {"budgets": {"VND": 200000, "USD": 50, "GBP": 50, "EUR": 50}}
    assert fx.apply_usd_budget(data, store, "50") and data["budgets"]["VND"] == 200000
    _set_rates(store, created_at=_ago(31))
    errors = fx.apply_usd_budget(data, store, "50")
    assert errors and "30 ngày" in errors[0]
    assert data["budgets"]["VND"] == 200000
    assert "budget_source" not in data


def test_usd_template_rejects_amounts_that_round_to_zero(app):
    store, _ = _store_api(app)
    _set_rates(store)
    assert fx.apply_usd_budget({"budgets": {}}, store, "0.001")
    assert fx.apply_usd_budget({"budgets": {}}, store, "0")
    assert fx.apply_usd_budget({"budgets": {}}, store, "-3")


def test_saved_usd_template_keeps_amounts_after_rate_change_unless_reconvert(app):
    store, _ = _store_api(app)
    _set_rates(store)
    data = builder.TemplateData().as_dict()
    assert not fx.apply_usd_budget(data, store, "50")
    stored = dict(data)
    _set_rates(store, {"VND": "26000", "GBP": "0.8", "EUR": "0.95"})
    assert "Tỷ giá đã đổi" in fx.template_rate_drift(stored, store)
    fn = _closure(app, "_apply_budget_input_mode")
    with app.test_request_context("/campaigns/new", method="POST", data={"budget_input_mode": "usd", "budget_usd": "50"}):
        from flask import request

        kept = builder.TemplateData(dict(stored))
        kept.budgets = {"VND": 1, "USD": 1, "GBP": 1, "EUR": 1}  # số trên form không được tin
        assert fn(kept, stored, request.form) == []
        assert kept.budgets["VND"] == 1270000.0, "giữ số cũ khi tỷ giá đổi"
    with app.test_request_context("/campaigns/new", method="POST", data={"budget_input_mode": "usd", "budget_usd": "50", "budget_reconvert": "1"}):
        from flask import request

        fresh = builder.TemplateData(dict(stored))
        assert fn(fresh, stored, request.form) == []
        assert fresh.budgets["VND"] == 1300000.0
        assert fresh.budget_source["rate_version"] > stored["budget_source"]["rate_version"]
    with app.test_request_context("/campaigns/new", method="POST", data={"budget_input_mode": "usd", "budget_usd": "60"}):
        from flask import request

        changed = builder.TemplateData(dict(stored))
        assert fn(changed, stored, request.form) == []
        assert changed.budgets["VND"] == 1560000.0, "đổi số USD thì quy đổi theo tỷ giá mới"
    with app.test_request_context("/campaigns/new", method="POST", data={"budget_input_mode": "currency"}):
        from flask import request

        manual = builder.TemplateData(dict(stored))
        assert fn(manual, stored, request.form) == []
        assert manual.budget_source is None and manual.budget_input_mode == "currency"


def test_template_page_shows_usd_toggle(client, app):
    store, _ = _store_api(app)
    page = client.get("/campaigns/new").get_data(as_text=True)
    assert 'name="budget_input_mode"' in page
    assert re.search(r'value="usd"[^>]*disabled', page), "chưa có tỷ giá thì không cho chọn USD"
    _set_rates(store)
    page = client.get("/campaigns/new").get_data(as_text=True)
    assert not re.search(r'value="usd"[^>]*disabled', page)
    assert "25400" in page


# ---------------- Bulk «Đặt theo USD» ----------------

def _campaign(api, advertiser, name, budget):
    return api.campaign_create(
        {
            "advertiser_id": advertiser,
            "campaign_name": name,
            "objective_type": "TRAFFIC",
            "operation_status": "ENABLE",
            "budget": budget,
            "budget_mode": "BUDGET_MODE_TOTAL",
            "budget_optimize_on": True,
        }
    )["campaign_id"]


def _mixed(client, app):
    store, api = _store_api(app)
    ids = {
        VND_ACC: _campaign(api, VND_ACC, "FX vnd", 1_000_000),
        USD_ACC: _campaign(api, USD_ACC, "FX usd", 100),
        GBP_ACC: _campaign(api, GBP_ACC, "FX gbp", 80),
        EUR_ACC: _campaign(api, EUR_ACC, "FX eur", 90),
    }
    client.get("/campaigns?refresh=1&include_inactive=1")
    return store, api, ids


def _plan_items(store):
    row = store._all("SELECT * FROM write_plans ORDER BY rowid DESC LIMIT 1")[0]
    return row, json.loads(row["items_json"])


def _preview(client, token, ids, op, value):
    return client.post(
        "/campaigns/bulk/preview",
        data={"csrf": token, "level": "campaign", "action": "budget", "budget_op": op, "budget_value": value, "items": [f"{a}:{o}" for a, o in ids.items()]},
    )


def test_set_usd_needs_a_usable_rate(client, app):
    store, api, ids = _mixed(client, app)
    token = _csrf(client, "/campaigns")
    resp = _preview(client, token, ids, "set_usd", "100")
    assert resp.status_code == 400 and "tỷ giá" in resp.get_data(as_text=True).lower()
    _set_rates(store, created_at=_ago(40))
    assert _preview(client, token, ids, "set_usd", "100").status_code == 400


def test_set_usd_mixed_currencies_sends_exact_preview_amounts_even_if_rate_changes(client, app):
    store, api, ids = _mixed(client, app)
    _set_rates(store)
    token = _csrf(client, "/campaigns")
    resp = _preview(client, token, ids, "set_usd", "100")
    assert resp.status_code == 200, resp.get_data(as_text=True)[:500]
    html = resp.get_data(as_text=True)
    assert "100 USD → 2540000 VND" in html and "làm tròn xuống" in html
    plan, items = _plan_items(store)
    by_adv = {item["advertiser_id"]: item for item in items}
    assert by_adv[VND_ACC]["new"] == 2_540_000
    assert by_adv[USD_ACC]["new"] == 100
    assert by_adv[GBP_ACC]["new"] == 79
    assert by_adv[EUR_ACC]["new"] == 92
    assert all(item["verdict"] != "block" for item in items), [(i["currency"], i["reasons"]) for i in items]
    _set_rates(store, {"VND": "30000", "GBP": "0.9", "EUR": "1.0"})
    before = len(mock_tiktok.campaign_budget_calls())
    done = client.post("/campaigns/bulk/execute", data={"csrf": token, "plan_id": plan["plan_id"], "digest": plan["digest"]})
    assert done.status_code == 302, done.get_data(as_text=True)[:500]
    sent = {call["advertiser_id"]: float(call["budget"]) for call in mock_tiktok.campaign_budget_calls()[before:]}
    assert sent == {VND_ACC: 2_540_000.0, USD_ACC: 100.0, GBP_ACC: 79.0, EUR_ACC: 92.0}


def test_set_usd_over_the_per_currency_cap_is_blocked(client, app):
    store, api, ids = _mixed(client, app)
    _set_rates(store)
    token = _csrf(client, "/campaigns")
    _preview(client, token, ids, "set_usd", "2500")
    plan, items = _plan_items(store)
    verdicts = {item["currency"]: item["verdict"] for item in items}
    assert verdicts["USD"] == "block"
    assert verdicts["VND"] == "block"
    assert verdicts["EUR"] == "block"
    assert verdicts["GBP"] != "block"
    before = len(mock_tiktok.campaign_budget_calls())
    client.post("/campaigns/bulk/execute", data={"csrf": token, "plan_id": plan["plan_id"], "digest": plan["digest"], "second_confirm": "1", "second_confirm_GBP": "1975", "second_confirm_value": "1975"})
    sent = {call["advertiser_id"] for call in mock_tiktok.campaign_budget_calls()[before:]}
    assert not sent & {VND_ACC, USD_ACC, EUR_ACC}


@pytest.mark.parametrize("usd", ["0.5", "1", "17.37", "99.999", "333.33"])
def test_guard_checks_exactly_the_number_that_will_be_sent(client, app, usd):
    """Bất biến: số Guard xét (item.new) == fx.convert cho mọi tiền tệ; số quá nhỏ bị chặn."""
    store, api, ids = _mixed(client, app)
    _set_rates(store)
    token = _csrf(client, "/campaigns")
    _preview(client, token, ids, "set_usd", usd)
    _plan, items = _plan_items(store)
    row = fx.load_rates(store)
    for item in items:
        expected = fx.convert(Decimal(usd), item["currency"], row)
        if expected <= 0:
            assert item["verdict"] == "block"
        else:
            assert Decimal(str(item["new"])) == expected, (item["currency"], item["new"], expected)


def test_fixed_amount_in_account_currency_still_refuses_mixed(client, app):
    store, api, ids = _mixed(client, app)
    _set_rates(store)
    token = _csrf(client, "/campaigns")
    assert _preview(client, token, ids, "set", "100").status_code == 400


def test_campaigns_dialog_offers_set_usd_only_with_rates(client, app):
    store, api, ids = _mixed(client, app)
    assert 'value="set_usd"' not in client.get("/campaigns").get_data(as_text=True)
    _set_rates(store)
    assert 'value="set_usd"' in client.get("/campaigns").get_data(as_text=True)


# ---------------- vá nợ RC: merge fail-closed ----------------

@pytest.mark.parametrize("bad", ["0", 0, "-5", -5, "nan", "inf", "-inf", "abc"])
@pytest.mark.parametrize("cbo", [True, False])
def test_merge_refuses_non_positive_or_non_finite_budget(bad, cbo):
    spec = builder.empty_spec()
    spec["campaign"]["budget_optimize_on"] = cbo
    spec["campaign"]["budget"] = 12_000_000
    spec["adgroup"]["budget"] = 12_000_000
    merged = builder.merge(spec, {"budget": bad})
    assert "Ngân sách không hợp lệ." in (merged.get("_errors") or [])
    assert merged["campaign"]["budget"] == 12_000_000 and merged["adgroup"]["budget"] == 12_000_000


@pytest.mark.parametrize("good", ["12000000", 12000000, "1500000.5"])
def test_merge_applies_positive_budget(good):
    spec = builder.empty_spec()
    spec["campaign"]["budget_optimize_on"] = True
    merged = builder.merge(spec, {"budget": good})
    assert not merged.get("_errors")
    assert merged["campaign"]["budget"] == float(good)
