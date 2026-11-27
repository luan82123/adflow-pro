"""Pixel thuộc Business Center chưa chia sẻ cho TKQC nào vẫn phải hiện để chọn «Một Pixel cho mọi TKQC».

Lỗi thật (máy khách, BC 958 TKQC mới): /pixel/list/ theo từng TKQC đều rỗng nên ô Pixel trống.
"""

from __future__ import annotations

import app as app_module
import mock_tiktok
from license import LicenseResult

BC = "7100000000000001001"
BC_ONLY = "7300000000000009001"


def _allow(monkeypatch):
    monkeypatch.setattr(
        app_module,
        "check_license",
        lambda *a, **k: LicenseResult(valid=True, tier="pro", features={"accounts", "oauth", "bulk", "wizard", "templates"}),
    )


def _csrf(client):
    client.get("/settings")
    with client.session_transaction() as sess:
        return sess["csrf"]


def test_bc_pixel_without_linked_accounts_is_listed_after_sync(app, client, monkeypatch):
    _allow(monkeypatch)
    with mock_tiktok._lock:
        mock_tiktok.STATE["pixels"].append(
            {"pixel_id": BC_ONLY, "pixel_code": "BCONLY", "pixel_name": "Pixel BC chưa chia sẻ", "bc_id": BC, "advertiser_id": "", "events": []}
        )
    store = app.extensions["adflow"]["store"]
    client.post("/sync", data={"csrf": _csrf(client)}, follow_redirects=True)
    rows = {row["pixel_id"]: row for row in store.list_pixels()}
    assert BC_ONLY in rows
    assert rows[BC_ONLY]["bc_id"] == BC
    assert rows[BC_ONLY]["linked_advertiser_ids"] == []
    # Pixel đã thấy qua TKQC không bị nhân đôi và vẫn giữ liên kết TKQC.
    assert rows["7300000000000003001"]["linked_advertiser_ids"]
    page = client.get("/campaigns/new").get_data(as_text=True)
    assert BC_ONLY in page


def test_bc_pixel_read_failure_keeps_old_bc_pixels(app, client, monkeypatch):
    _allow(monkeypatch)
    with mock_tiktok._lock:
        mock_tiktok.STATE["pixels"].append(
            {"pixel_id": BC_ONLY, "pixel_code": "BCONLY", "pixel_name": "Pixel BC chưa chia sẻ", "bc_id": BC, "advertiser_id": "", "events": []}
        )
    store = app.extensions["adflow"]["store"]
    client.post("/sync", data={"csrf": _csrf(client)}, follow_redirects=True)
    assert BC_ONLY in {row["pixel_id"] for row in store.list_pixels()}

    real = app_module.TikTokAPI.bc_asset_get

    def flaky(self, bc_id, asset_type, page=1):
        if asset_type == "PIXEL":
            raise app_module.TikTokError("boom", code=50000)
        return real(self, bc_id, asset_type, page=page)

    monkeypatch.setattr(app_module.TikTokAPI, "bc_asset_get", flaky)
    page = client.post("/sync", data={"csrf": _csrf(client)}, follow_redirects=True).get_data(as_text=True)
    assert BC_ONLY in {row["pixel_id"] for row in store.list_pixels()}
    assert "Không đọc được Pixel của Business Center" in page


def test_no_pixel_anywhere_is_reported(app, client, monkeypatch):
    _allow(monkeypatch)
    with mock_tiktok._lock:
        mock_tiktok.STATE["pixels"].clear()
    page = client.post("/sync", data={"csrf": _csrf(client)}, follow_redirects=True).get_data(as_text=True)
    assert "Không tìm thấy Pixel nào" in page


def test_bc_pixel_permission_error_is_reported(app, client, monkeypatch):
    _allow(monkeypatch)
    real = app_module.TikTokAPI.bc_asset_get

    def denied(self, bc_id, asset_type, page=1):
        if asset_type == "PIXEL":
            raise app_module.TikTokError("No permission to operate", code=40001)
        return real(self, bc_id, asset_type, page=page)

    monkeypatch.setattr(app_module.TikTokAPI, "bc_asset_get", denied)
    page = client.post("/sync", data={"csrf": _csrf(client)}, follow_redirects=True).get_data(as_text=True)
    assert "Không đọc được Pixel của Business Center" in page


def test_reload_button_reads_pixels_now_and_reports(app, client, monkeypatch):
    _allow(monkeypatch)
    store = app.extensions["adflow"]["store"]
    store.replace_pixels([])
    with mock_tiktok._lock:
        mock_tiktok.STATE["pixels"].append(
            {"pixel_id": BC_ONLY, "pixel_code": "BCONLY", "pixel_name": "Pixel BC chưa chia sẻ", "bc_id": BC, "advertiser_id": "", "events": []}
        )
    page = client.get("/campaigns/new").get_data(as_text=True)
    assert 'id="pixel-reload"' in page
    resp = client.post("/api/pixels/reload", data={"csrf": _csrf(client)})
    data = resp.get_json()
    assert resp.status_code == 200 and data["ok"]
    ids = {p["pixel_id"] for p in data["pixels"]}
    assert BC_ONLY in ids and "7300000000000003001" in ids
    assert data["accounts_read"] == data["accounts_total"] > 0
    assert data["errors"] == []
    assert BC_ONLY in {row["pixel_id"] for row in store.list_pixels()}


def test_reload_reports_tiktok_errors(app, client, monkeypatch):
    _allow(monkeypatch)

    def boom(self, adv, pixel_id=""):
        raise app_module.TikTokError("No permission to operate pixel", code=40001)

    monkeypatch.setattr(app_module.TikTokAPI, "pixel_list", boom)
    data = client.post("/api/pixels/reload", data={"csrf": _csrf(client)}).get_json()
    assert data["ok"] and data["accounts_failed"] == data["accounts_total"]
    assert any("No permission" in e for e in data["errors"])


def test_reload_stage_bc_is_fast_and_stage_accounts_reads_only_active(app, client, monkeypatch):
    _allow(monkeypatch)
    store = app.extensions["adflow"]["store"]
    with mock_tiktok._lock:
        mock_tiktok.STATE["pixels"].append(
            {"pixel_id": BC_ONLY, "pixel_code": "BCONLY", "pixel_name": "Pixel BC chưa chia sẻ", "bc_id": BC, "advertiser_id": "", "events": []}
        )
    calls = []
    real = app_module.TikTokAPI.pixel_list

    def spy(self, adv, pixel_id=""):
        calls.append(adv)
        return real(self, adv, pixel_id)

    monkeypatch.setattr(app_module.TikTokAPI, "pixel_list", spy)
    first = client.post("/api/pixels/reload", data={"csrf": _csrf(client), "stage": "bc"}).get_json()
    assert first["ok"] and calls == [] and BC_ONLY in {p["pixel_id"] for p in first["pixels"]}
    second = client.post("/api/pixels/reload", data={"csrf": _csrf(client), "stage": "accounts"}).get_json()
    active = [row["advertiser_id"] for row in store.list_accounts() if row.get("status") == "STATUS_ENABLE"]
    assert second["scope"] == "active" and sorted(calls) == sorted(active)
