"""QL-29: báo cáo 3 cấp + chọn cột + khoảng ngày + xuất CSV/XLSX. Chỉ đọc."""

import io
import json
import re
import zipfile
from datetime import date

import pytest

import license as lic_mod
import mock_tiktok
import reports
from tests.test_qa_r18 import _csrf
from tiktok_api import TikTokAPI, TikTokError

VND = "7200000000000002001"
USD = "7200000000000002010"
GBP = "7200000000000002011"


def _store_api(app):
    store = app.extensions["adflow"]["store"]
    config = app.extensions["adflow"]["config"]
    return store, TikTokAPI(config.api_base, store.read_token(), mode="mock")


def _campaign(api, adv, name, budget=1_000_000):
    return api.campaign_create(
        {"advertiser_id": adv, "campaign_name": name, "objective_type": "TRAFFIC", "operation_status": "ENABLE",
         "budget": budget, "budget_mode": "BUDGET_MODE_TOTAL", "budget_optimize_on": True}
    )["campaign_id"]


# ---------------- ngày ----------------

@pytest.mark.parametrize(
    "preset,start,end",
    [
        ("today", "2026-11-27", "2026-11-27"),
        ("yesterday", "2026-11-26", "2026-11-26"),
        ("7d", "2026-11-20", "2026-11-26"),
        ("30d", "2026-10-28", "2026-11-26"),
        ("this_month", "2026-11-01", "2026-11-27"),
    ],
)
def test_presets(preset, start, end):
    assert reports.resolve_range(preset, today=date(2026, 11, 27))[:2] == (start, end)


@pytest.mark.parametrize(
    "start,end",
    [("2026-11-10", "2026-11-01"), ("2025-01-01", "2026-11-01"), ("2026-12-10", "2026-12-12"), ("abc", "2026-11-01")],
)
def test_custom_range_errors(start, end):
    with pytest.raises(reports.ReportError):
        reports.resolve_range("custom", start, end, today=date(2026, 11, 27))


# ---------------- client + mock ----------------

def test_monitor_report_now_sends_dates_and_mock_requires_them(app):
    store, api = _store_api(app)
    api.report_integrated(VND)
    call = mock_tiktok.report_calls()[-1]
    assert call["start"] and call["end"], "RC không gửi ngày; TikTok bắt buộc"
    with pytest.raises(TikTokError) as exc:
        api._request("GET", "/report/integrated/get/", params={"advertiser_id": VND, "report_type": "BASIC", "data_level": "AUCTION_ADVERTISER", "dimensions": ["advertiser_id"], "metrics": ["spend"]})
    assert str(exc.value.code) == "40002"


def test_mock_rejects_bad_report_params(app):
    store, api = _store_api(app)
    base = dict(data_level="AUCTION_CAMPAIGN", dimensions=["campaign_id"], metrics=["spend"], start_date="2026-11-01", end_date="2026-11-02")
    with pytest.raises(TikTokError):
        api.report_page(advertiser_ids=[str(7200000000000002001 + i) for i in range(6)], **base)
    with pytest.raises(TikTokError):
        api.report_page(advertiser_ids=[VND], **{**base, "dimensions": ["adgroup_id"]})
    with pytest.raises(TikTokError):
        api.report_page(advertiser_ids=[VND], **{**base, "page_size": 5000})
    with pytest.raises(TikTokError):
        api.report_page(advertiser_ids=[VND], **{**base, "dimensions": ["campaign_id", "stat_time_day"], "start_date": "2026-09-01", "end_date": "2026-11-01"})


# ---------------- fetch ----------------

def test_fetch_batches_by_five_and_keeps_currency_per_row(app):
    store, api = _store_api(app)
    _campaign(api, VND, "RP vnd")
    _campaign(api, USD, "RP usd", 100)
    accounts = store.list_accounts()
    before = len(mock_tiktok.report_calls())
    data = reports.fetch(store, api, accounts, "campaign", "2026-11-01", "2026-11-07", reports.DEFAULT_COLUMNS)
    calls = mock_tiktok.report_calls()[before:]
    assert len(calls) == (len(accounts) + 4) // 5
    assert all(len(call["ids"]) <= 5 for call in calls)
    by_name = {row["name"]: row for row in data["rows"]}
    assert by_name["RP vnd"]["currency"] == "VND" and by_name["RP usd"]["currency"] == "USD"
    assert by_name["RP vnd"]["values"]["spend"] > 0


def test_one_failing_account_does_not_hide_the_others(app, monkeypatch):
    store, api = _store_api(app)
    _campaign(api, VND, "RP ok")
    _campaign(api, GBP, "RP gbp", 80)
    monkeypatch.setenv("ADFLOW_MOCK_REPORT_FAIL_ADV", GBP)
    data = reports.fetch(store, api, store.list_accounts(), "campaign", "2026-11-01", "2026-11-07", ["spend"])
    assert [err["advertiser_id"] for err in data["errors"]] == [GBP]
    assert "RP ok" in {row["name"] for row in data["rows"]}
    assert data["errors"][0]["name"]


def test_cache_then_refresh_and_errors_are_not_cached(app, monkeypatch):
    store, api = _store_api(app)
    _campaign(api, VND, "RP cache")
    accounts = [row for row in store.list_accounts() if row["advertiser_id"] == VND]
    reports.fetch(store, api, accounts, "campaign", "2026-11-01", "2026-11-07", ["spend"])
    before = len(mock_tiktok.report_calls())
    again = reports.fetch(store, api, accounts, "campaign", "2026-11-01", "2026-11-07", ["spend"])
    assert again["cached"] and len(mock_tiktok.report_calls()) == before
    reports.fetch(store, api, accounts, "campaign", "2026-11-01", "2026-11-07", ["spend"], refresh=True)
    assert len(mock_tiktok.report_calls()) == before + 1
    monkeypatch.setenv("ADFLOW_MOCK_REPORT_FAIL_ADV", VND)
    reports.fetch(store, api, accounts, "campaign", "2026-11-08", "2026-11-09", ["spend"])
    monkeypatch.delenv("ADFLOW_MOCK_REPORT_FAIL_ADV")
    fresh = reports.fetch(store, api, accounts, "campaign", "2026-11-08", "2026-11-09", ["spend"])
    assert not fresh["cached"] and not fresh["errors"]


def test_ad_level(app):
    store, api = _store_api(app)
    with mock_tiktok._lock:
        mock_tiktok.STATE["ads"].append({"advertiser_id": VND, "ad_id": "1799000000000000001", "ad_name": "RP quảng cáo", "adgroup_id": "1", "campaign_name": "RP camp"})
    data = reports.fetch(store, api, [row for row in store.list_accounts() if row["advertiser_id"] == VND], "ad", "2026-11-01", "2026-11-02", ["spend", "clicks"])
    assert any(row["name"] == "RP quảng cáo" for row in data["rows"])


# ---------------- tổng + định dạng ----------------

def test_totals_never_mix_currencies_and_derive_ratios():
    rows = [
        {"currency": "VND", "values": {"spend": 100000.0, "impressions": 1000.0, "clicks": 10.0, "reach": 800.0, "ctr": 1.0, "conversion": 2.0}},
        {"currency": "VND", "values": {"spend": 300000.0, "impressions": 3000.0, "clicks": 30.0, "reach": 900.0, "ctr": 1.0, "conversion": None}},
        {"currency": "USD", "values": {"spend": 5.0, "impressions": 100.0, "clicks": 4.0, "reach": 90.0, "ctr": 4.0, "conversion": 1.0}},
    ]
    cols = ["spend", "impressions", "clicks", "ctr", "cpc", "reach", "conversion", "cost_per_conversion"]
    totals = {t["currency"]: t["values"] for t in reports.totals_by_currency(rows, cols)}
    assert totals["VND"]["spend"] == 400000.0 and totals["USD"]["spend"] == 5.0
    assert totals["VND"]["ctr"] == pytest.approx(1.0)
    assert totals["VND"]["cpc"] == pytest.approx(10000.0)
    assert totals["VND"]["reach"] is None
    assert totals["VND"]["cost_per_conversion"] == pytest.approx(200000.0)


@pytest.mark.parametrize("raw,expected", [("-", None), ("", None), ("12.5", 12.5), ("1,234", 1234.0), ("nan", None), (None, None)])
def test_dash_is_not_zero(raw, expected):
    assert reports.to_number(raw) == expected


def test_format_values():
    assert reports.fmt_value("spend", 1234567.0, "VND") == "1.234.567"
    assert reports.fmt_value("spend", 1234.5, "USD") == "1.234,50"
    assert reports.fmt_value("ctr", 1.234, "") == "1,23%"
    assert reports.fmt_value("reach", None, "VND") == "—"


# ---------------- trang + xuất ----------------

def test_reports_page_reads_only_when_asked(client, app, monkeypatch):
    store, api = _store_api(app)
    _campaign(api, VND, "RP trang")
    calls = []
    real = TikTokAPI._request

    def spy(self, method, path, **kw):
        calls.append((method, path))
        return real(self, method, path, **kw)

    monkeypatch.setattr(TikTokAPI, "_request", spy)
    page = client.get("/reports").get_data(as_text=True)
    assert 'id="rp-empty"' in page and not calls
    page = client.get(f"/reports?run=1&advertiser_id={VND}&preset=7d").get_data(as_text=True)
    assert "RP trang" in page and 'data-total="VND"' in page
    assert calls and set(calls) == {("GET", "/report/integrated/get/")}
    calls.clear()
    cached = client.get(f"/reports?advertiser_id={VND}&preset=7d").get_data(as_text=True)
    assert "RP trang" in cached and "bản lưu" in cached and not calls


def test_reports_page_shows_range_error(client):
    page = client.get("/reports?run=1&preset=custom&start=2026-11-10&end=2026-11-01").get_data(as_text=True)
    assert 'id="rp-error"' in page


def test_export_csv_has_bom_and_blocks_formulas(client, app):
    store, api = _store_api(app)
    _campaign(api, VND, "=HYPERLINK(\"http://x\")")
    client.get(f"/reports?run=1&advertiser_id={VND}&preset=7d")
    resp = client.get(f"/reports/export?fmt=csv&advertiser_id={VND}&preset=7d")
    assert resp.status_code == 200
    body = resp.data
    assert body.startswith(b"\xef\xbb\xbf")
    text = body.decode("utf-8-sig")
    assert "'=HYPERLINK" in text
    assert "Chi tiêu" in text.splitlines()[0]


def test_export_xlsx_is_a_valid_workbook(client, app):
    store, api = _store_api(app)
    _campaign(api, VND, "RP excel")
    client.get(f"/reports?run=1&advertiser_id={VND}&preset=7d")
    resp = client.get(f"/reports/export?fmt=xlsx&advertiser_id={VND}&preset=7d")
    assert resp.status_code == 200
    archive = zipfile.ZipFile(io.BytesIO(resp.data))
    assert {"[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml"} <= set(archive.namelist())
    sheet = archive.read("xl/worksheets/sheet1.xml").decode("utf-8")
    assert "RP excel" in sheet and 't="inlineStr"' in sheet and "<f>" not in sheet
    assert re.search(r"<v>[0-9.]+</v>", sheet)


def test_export_without_data_redirects(client):
    resp = client.get("/reports/export?fmt=csv&preset=yesterday")
    assert resp.status_code in (302, 303)


def test_columns_are_saved_per_user_and_level(client, app):
    store, api = _store_api(app)
    token = _csrf(client, "/reports")
    resp = client.post("/reports/columns", data={"csrf": token, "level": "adgroup", "columns": ["spend", "clicks", "bogus"]})
    assert resp.status_code in (302, 303)
    email = store._all("SELECT email FROM users LIMIT 1")[0]["email"]
    assert reports.load_columns(store, email, "adgroup") == ["spend", "clicks"]
    assert reports.load_columns(store, email, "campaign") == reports.DEFAULT_COLUMNS
    client.post("/reports/columns", data={"csrf": token, "level": "adgroup", "reset": "1"})
    assert reports.load_columns(store, email, "adgroup") == reports.DEFAULT_COLUMNS


def test_reports_feature_is_pro_and_up():
    assert "reports" not in lic_mod.TIER_FEATURES["basic"]
    for tier in ("pro", "agency", "ai"):
        assert "reports" in lic_mod.TIER_FEATURES[tier]
    assert lic_mod.NAV_FEATURES["reports"] == "reports"


def test_nav_has_reports_link(client):
    assert 'data-nav-key="reports"' in client.get("/accounts").get_data(as_text=True)
