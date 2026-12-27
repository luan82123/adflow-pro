"""Tracking: cột lãi lỗ trong Báo cáo, trang Tracking, và tắt hoàn toàn khi chưa cấu hình."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import appconfig
import reports
import tracking
from tests.test_qa_r18 import _csrf
from tests.test_ql29_reports import VND, _campaign, _store_api

FX = {"version": 1, "rates": {"VND": tracking.Decimal(25000), "GBP": tracking.Decimal("0.8"), "EUR": tracking.Decimal("0.9")}}


@pytest.fixture()
def server(monkeypatch):
    state = {"calls": [], "replies": {}}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["calls"].append((self.path, body))
            status, reply = state["replies"].get(self.path, (200, {"ok": True}))
            data = json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setenv("ADFLOW_TRACK_URL", f"http://127.0.0.1:{httpd.server_port}")
    yield state
    httpd.shutdown()
    httpd.server_close()


def _overview():
    return {
        "ok": True,
        "workspace": {"postback_key": "k" * 48, "pixel_code": "CPIXEL123", "has_token": 1},
        "links": [
            {"slug": "aaaaaaaaaa", "name": "Offer <b>1</b>", "target_url": "https://offer.test/?s={click_id}", "active": 1},
            {"slug": "bbbbbbbbbb", "name": "Đã tắt", "target_url": "https://offer.test/?s={click_id}", "active": 0},
        ],
        "clicks": [{"slug": "aaaaaaaaaa", "n": 7}],
        "orders": [{"slug": "aaaaaaaaaa", "n": 2}],
        "recent": [{"txid": "T1", "status": "approved", "payout": None, "currency": "", "ts": 1790000000, "send_state": "skipped", "attempts": 0, "last_error": "no_click", "link": None}],
    }


def _row(object_id, currency="USD", spend=10.0):
    return {"object_id": object_id, "currency": currency, "values": {"spend": spend}}


def _order(object_id, payout, currency="USD", approved=1, unpriced=0):
    return {"id": object_id, "currency": currency, "orders": 1, "approved": approved, "payout": payout, "unpriced": unpriced}


def test_profit_only_where_the_money_is_known(monkeypatch):
    monkeypatch.setattr(tracking.fx, "usable", lambda row: (row is not None, ""))
    rows = [_row("win"), _row("noorder"), _row("untracked"), _row("vnd", "VND", 100000.0), _row("nocur"), _row("unpriced"), _row("pending")]
    data = {
        "clicks": [{"id": key, "clicks": 5} for key in ("win", "noorder", "vnd", "nocur", "unpriced", "pending")],
        "orders": [
            _order("win", 25), _order("vnd", 10), _order("nocur", 9, ""), _order("unpriced", 5, unpriced=1), _order("pending", None, approved=0),
        ],
    }
    tracking.attach(rows, data, FX)
    got = {row["object_id"]: (row["values"]["t_payout"], row["values"]["t_profit"]) for row in rows}
    assert got == {
        "win": (25, 15), "noorder": (0, -10), "untracked": (None, None), "vnd": (250000, 150000),
        "nocur": (None, None), "unpriced": (None, None), "pending": (0, -10),
    }
    usd = next(t for t in reports.totals_by_currency(rows, ["spend", "t_profit", "t_roi"]) if t["currency"] == "USD")
    # win + noorder + pending: lãi -5 trên 30 chi tiêu; ba dòng không rõ tiền đứng ngoài.
    assert usd["values"]["t_profit"] == -5
    assert usd["values"]["t_roi"] == pytest.approx(-5 / 30 * 100)
    tracking.attach(rows, data, None)
    assert next(r for r in rows if r["object_id"] == "vnd")["values"]["t_payout"] is None  # hết hạn tỷ giá


def test_hidden_when_not_configured(client, monkeypatch):
    monkeypatch.delenv("ADFLOW_TRACK_URL", raising=False)
    assert client.get("/tracking").status_code == 404
    assert 'data-nav-key="tracking"' not in client.get("/reports").get_data(as_text=True)


def test_license_only_goes_to_https(monkeypatch):
    for bad in ("http://track.test", "https://user@track.test", "https://track.test/x", "ftp://track.test"):
        monkeypatch.setenv("ADFLOW_TRACK_URL", bad)
        assert appconfig.track_url() == ""
    monkeypatch.setenv("ADFLOW_TRACK_URL", "https://track.test/")
    assert appconfig.track_url() == "https://track.test"


def test_page_lists_links_and_template_offers_active_ones(client, server):
    server["replies"]["/v1/overview"] = (200, _overview())
    page = client.get("/tracking").get_data(as_text=True)
    assert "/c/aaaaaaaaaa?c=__CAMPAIGN_ID__&amp;g=__AID__&amp;a=__CID__" in page
    assert "/p/" + "k" * 48 + "?click_id={click_id}" in page
    assert "Offer &lt;b&gt;1" in page and "7 click, 2 đơn" in page and "Không khớp click nào" in page
    form = client.get("/wizard").get_data(as_text=True)
    assert 'list="tracking-links"' in form and "/c/aaaaaaaaaa" in form and "/c/bbbbbbbbbb" not in form


def test_create_link_and_error_text(client, app, server):
    token = _csrf(client)
    client.post("/tracking", data={"action": "link", "csrf": token, "name": "A", "target_url": "https://o.test/{click_id}"})
    path, body = server["calls"][-1]
    assert path == "/v1/links/create" and body["name"] == "A"
    assert body["installation_id"] == app.extensions["adflow"]["store"].installation_id()
    server["replies"]["/v1/links/create"] = (400, {"ok": False, "error": "target_click_id"})
    server["replies"]["/v1/overview"] = (200, _overview())
    page = client.post("/tracking", data={"action": "link", "csrf": token, "name": "A", "target_url": "x"}, follow_redirects=True).get_data(as_text=True)
    assert "phải có {click_id}" in page
    assert client.post("/tracking", data={"action": "nope", "csrf": token}).status_code == 404


def test_report_shows_profit_and_survives_a_server_error(client, app, server):
    store, api = _store_api(app)
    cid = _campaign(api, VND, "Chiến dịch tracking")
    server["replies"]["/v1/report"] = (200, {"ok": True, "clicks": [{"id": cid, "clicks": 12}], "orders": [_order(cid, 1000, "VND")]})
    page = client.get("/reports?run=1").get_data(as_text=True)
    assert "Lãi/lỗ" in page and "Chọn cột (14/15)" in page
    sent = [body for path, body in server["calls"] if path == "/v1/report"][-1]
    assert sent["level"] == "campaign" and (sent["end"] - sent["start"]) == 7 * 86400
    lines = client.get("/reports/export?fmt=csv").get_data().decode("utf-8-sig").splitlines()
    assert "ID,Chi tiêu,Click tracking,Đơn,Đơn duyệt,Hoa hồng,Lãi/lỗ,ROI (%),Hiển thị" in lines[0]
    assert any(",12," in line and "1000.0,-" in line and "'-" not in line for line in lines if cid in line)
    server["replies"]["/v1/report"] = (500, {"ok": False, "error": "error"})
    page = client.get("/reports?run=1").get_data(as_text=True)
    assert 'id="rp-tracking-error"' in page and "Chiến dịch tracking" in page and ">Lãi/lỗ<" not in page
    client.get("/reports?run=1&level=ad")
    assert not any(body.get("level") == "ad" for _, body in server["calls"])
