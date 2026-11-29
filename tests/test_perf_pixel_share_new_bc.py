"""29/11/2026: app lag + pixel không share được cho TKQC mới vào BC.

- pixels_for_account có chỉ mục (PixelList): trang Mapping/wizard không còn O(TK x pixel).
- Trang Mapping mở lại trong 10 phút không gọi lại TikTok cho từng TK.
- Trang Pixel chia trang bảng mapping.
- TKQC mới vào BC (chưa Đồng bộ) vẫn chia sẻ được pixel: đọc lại TK của BC rồi kiểm lại.
"""

import sqlite3

import builder
import mock_tiktok
from tests.test_qa_r18 import _csrf

BC = "7100000000000001001"
PX = "7300000000000003001"  # pixel của BC Hà Nội
NEW = "7200000000000002050"


def _add_to_mock_bc(adv=NEW, bc=BC):
    with mock_tiktok._lock:
        mock_tiktok.STATE["advertisers"].append(
            {"advertiser_id": adv, "bc_id": bc, "bc_ids": [bc], "name": "TK mới vào BC", "advertiser_name": "TK mới vào BC",
             "status": "STATUS_ENABLE", "currency": "VND", "balance": 0, "timezone": "Asia/Ho_Chi_Minh"}
        )


def _flashes(client):
    with client.session_transaction() as sess:
        return [m for _, m in sess.get("_flashes", [])]


# ---------- chỉ mục pixel ----------

def test_pixel_list_index_matches_linear_scan_and_resets_on_change():
    rows = [
        {"pixel_id": "1", "advertiser_id": "A", "linked_advertiser_ids": ["B"]},
        {"pixel_id": "2", "advertiser_id": "", "linked_advertiser_ids": ["A", "C"]},
        {"pixel_id": "3", "advertiser_id": "C", "linked_advertiser_ids": []},
    ]
    indexed = builder.PixelList(rows)
    for adv in ("A", "B", "C", "Z"):
        assert builder.pixels_for_account(indexed, adv) == builder.pixels_for_account(list(rows), adv)
    indexed.append({"pixel_id": "4", "advertiser_id": "Z"})
    assert [p["pixel_id"] for p in builder.pixels_for_account(indexed, "Z")] == ["4"]
    # trả bản sao: sửa kết quả không làm hỏng chỉ mục
    builder.pixels_for_account(indexed, "A").clear()
    assert len(builder.pixels_for_account(indexed, "A")) == 2


def test_database_uses_wal(app):
    store = app.extensions["adflow"]["store"]
    mode = sqlite3.connect(store.db_path).execute("PRAGMA journal_mode").fetchone()[0]
    assert mode.lower() == "wal"


# ---------- trang Mapping không gọi lại TikTok mỗi lần mở ----------

def test_mapping_reopen_does_not_reread_identities(client, app, monkeypatch):
    from tiktok_api import TikTokAPI

    store = app.extensions["adflow"]["store"]
    calls = []
    real = TikTokAPI.identity_get

    def counting(self, *args, **kwargs):
        calls.append(args[0] if args else "")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(TikTokAPI, "identity_get", counting)
    tid = store.save_template("Mẫu", builder.empty_spec())
    token = _csrf(client, "/campaigns/new")
    ids = ["7200000000000002001", "7200000000000002003"]
    client.post("/bulk_mapping", data={"csrf": token, "template_id": str(tid), "ids": ids})
    first = len(calls)
    assert first >= len(ids)
    client.get("/bulk-mapping")
    client.get("/bulk-mapping")
    assert len(calls) == first


# ---------- trang Pixel nhẹ ----------

def test_pixel_page_paginates_mapping_rows(client, app):
    store = app.extensions["adflow"]["store"]
    rows = store.list_accounts()
    extra = [{"advertiser_id": f"72999{i:05d}", "bc_id": BC, "name": f"TK {i}", "status": "STATUS_ENABLE", "currency": "VND"} for i in range(700)]
    store.replace_accounts(rows + extra)
    pixels = store.list_pixels()
    for pixel in pixels:
        if pixel["pixel_id"] == PX:
            pixel["linked_advertiser_ids"] = sorted(set(pixel["linked_advertiser_ids"]) | {row["advertiser_id"] for row in extra})
    store.replace_pixels(pixels)
    html = client.get(f"/assets/pixels?bc_id={BC}").get_data(as_text=True)
    assert html.count('name="advertiser_id"') <= 300
    assert "page=2" in html
    page3 = client.get(f"/assets/pixels?bc_id={BC}&page=3").get_data(as_text=True)
    assert 'name="advertiser_id"' in page3
    only = client.get(f"/assets/pixels?bc_id={BC}&q=7299900699").get_data(as_text=True)
    assert only.count('name="advertiser_id"') == 1


# ---------- TKQC mới vào BC ----------

def test_share_pixel_to_account_added_to_bc_after_last_sync(client, app):
    store = app.extensions["adflow"]["store"]
    _add_to_mock_bc()
    assert NEW not in {row["advertiser_id"] for row in store.list_accounts()}
    token = _csrf(client, "/assets/pixels")
    client.post("/assets/pixels/link", data={"csrf": token, "bc_id": BC, "pixel_id": PX, "advertiser_ids": [NEW]})
    notes = " ".join(_flashes(client))
    assert "Đã cập nhật liên kết pixel" in notes, notes
    assert "khác Business Center" not in notes
    pixel = next(row for row in store.list_pixels() if row["pixel_id"] == PX)
    assert NEW in pixel["linked_advertiser_ids"]
    account = next(row for row in store.list_accounts() if row["advertiser_id"] == NEW)
    assert BC in account["bc_ids"]


def test_wizard_share_pixel_to_account_added_to_bc_after_last_sync(client, app):
    _add_to_mock_bc()
    token = _csrf(client, "/campaigns/new")
    resp = client.post("/wizard/share-pixel", data={"csrf": token, "pixel_id": PX, "advertiser_ids": [NEW]})
    assert resp.status_code == 200, resp.get_json()
    assert NEW in resp.get_json()["linked_advertiser_ids"]


def test_account_outside_the_pixel_bc_is_still_refused(client, app):
    store = app.extensions["adflow"]["store"]
    other = "7200000000000002051"
    _add_to_mock_bc(other, "7100000000000001003")
    token = _csrf(client, "/assets/pixels")
    client.post("/assets/pixels/link", data={"csrf": token, "bc_id": BC, "pixel_id": PX, "advertiser_ids": [other]})
    notes = " ".join(_flashes(client))
    assert "Chỉ chia sẻ pixel cho tài khoản cùng Business Center" in notes
    pixel = next(row for row in store.list_pixels() if row["pixel_id"] == PX)
    assert other not in pixel["linked_advertiser_ids"]


def test_refresh_bc_accounts_button_adds_new_account_without_touching_others(client, app):
    store = app.extensions["adflow"]["store"]
    before = {row["advertiser_id"]: row for row in store.list_accounts()}
    pixels_before = len(store.list_pixels())
    _add_to_mock_bc()
    token = _csrf(client, "/assets/pixels")
    client.post("/assets/pixels/refresh-accounts", data={"csrf": token, "bc_id": BC})
    assert any("Đã thêm 1 TKQC mới" in m for m in _flashes(client))
    after = {row["advertiser_id"]: row for row in store.list_accounts()}
    assert set(after) == set(before) | {NEW}
    for adv, row in before.items():
        assert after[adv]["status"] == row["status"] and after[adv]["bc_ids"] == row["bc_ids"]
    assert len(store.list_pixels()) == pixels_before
    html = client.get(f"/assets/pixels?bc_id={BC}").get_data(as_text=True)
    assert NEW in html
