"""V2 (yêu cầu 28/11 14:07): trang lên chiến dịch có nút tự liên kết khi thiếu pixel / thiếu tài khoản TikTok (kênh)."""
import json

import builder
import mock_tiktok


def _csrf(client):
    client.get("/settings")
    with client.session_transaction() as sess:
        return sess["csrf"]


def _draft(app, objective="LEAD_GENERATION", pixel_id=""):
    spec = builder.empty_spec()
    spec["campaign"]["objective_type"] = objective
    spec["campaign"]["campaign_name"] = "Lead"
    spec["adgroup"]["promotion_target_type"] = "EXTERNAL_WEBSITE"
    spec["adgroup"]["pixel_id"] = pixel_id
    spec["adgroup"]["adgroup_name"] = "Nhom"
    spec["ad"]["ad_texts"] = ["x"]
    spec["ad"]["identity_type"] = "TT_USER"
    spec["ad"]["landing_page_url"] = "https://example.com"
    app.extensions["adflow"]["store"].save_wizard_draft("fix", spec, "fix", "admin@adflow.local")


def _setup(app, client, adv, bc_id):
    store = app.extensions["adflow"]["store"]
    # TK này mất hết pixel và tài khoản TikTok; BC còn 1 pixel cấp BC chưa liên kết.
    pixels = [p for p in store.list_pixels() if adv not in builder.pixel_links(p)]
    # /bc/asset/get/ trả pixel của BC với mã chữ (pixel_code) làm ID; /pixel/list/ của TK trả ID số.
    bc_pixel = {"pixel_id": "CBCPIXEL77", "name": "Pixel BC", "bc_id": bc_id, "advertiser_id": "", "linked_advertiser_ids": [], "events": []}
    store.replace_pixels(pixels + [bc_pixel])
    with mock_tiktok._lock:
        mock_tiktok.STATE["pixels"] = [r for r in mock_tiktok.STATE["pixels"] if r["advertiser_id"] != adv] + [
            {"pixel_id": "7399000000000000077", "pixel_code": "CBCPIXEL77", "pixel_name": "Pixel BC", "bc_id": bc_id, "advertiser_id": "", "events": []}
        ]
        mock_tiktok.STATE["pixel_links"] = [r for r in mock_tiktok.STATE["pixel_links"] if adv not in r["advertiser_ids"]]
    store.replace_identities([r for r in store.list_identities() if str(r.get("advertiser_id")) != adv])
    with mock_tiktok._lock:
        mock_tiktok.STATE["identities"] = [r for r in mock_tiktok.STATE["identities"] if r["advertiser_id"] != adv]
    _draft(app, pixel_id=bc_pixel["pixel_id"])
    token = _csrf(client)
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = "fix"
        sess["selected"] = [adv]
        sess["csrf"] = token
    return token, bc_pixel


def test_mapping_offers_autofix_and_links_pixel_and_tiktok_account(client, app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    adv, bc_id = "7200000000000002001", "7100000000000001001"
    token, bc_pixel = _setup(app, client, adv, bc_id)
    html = client.get("/bulk-mapping").get_data(as_text=True)
    assert 'id="autofix"' in html and "Tự liên kết cho 1 tài khoản" in html
    assert "Tự liên kết pixel + TikTok" in html
    links = []
    from tiktok_api import TikTokAPI

    real = TikTokAPI.bc_pixel_link_update
    monkeypatch.setattr(TikTokAPI, "bc_pixel_link_update", lambda self, body: links.append(body) or real(self, body))
    res = client.post("/bulk/autofix", data={"csrf": token, "ids": adv}).get_json()
    assert res["ok"] and res["fixed"] == 1 and res["failed"] == 0, res
    assert links and links[0]["pixel_code"] == "CBCPIXEL77" and links[0]["advertiser_ids"] == [adv] and "pixel_id" not in links[0]
    # Sau khi liên kết, app đọc lại pixel của TK: dùng ID số thật, không còn dòng mã chữ trùng.
    mine_px = [p for p in store.list_pixels() if adv in builder.pixel_links(p)]
    assert [p["pixel_id"] for p in mine_px] == ["7399000000000000077"]
    assert not any(p["pixel_id"] == "CBCPIXEL77" for p in store.list_pixels())
    assign = mock_tiktok.STATE["tt_assigns"][-1]
    assert assign == {"bc_id": bc_id, "asset_id": "TTBC1001", "advertiser_id": adv}
    mine = [r for r in store.list_identities() if str(r.get("advertiser_id")) == adv]
    assert mine and mine[0]["identity_type"] == "BC_AUTH_TT" and mine[0]["identity_authorized_bc_id"] == bc_id
    # Tải lại: hết bị chặn, không còn nút.
    again = client.get("/bulk-mapping").get_data(as_text=True)
    assert 'id="autofix"' not in again


def test_already_linked_tiktok_account_is_only_synced(client, app):
    store = app.extensions["adflow"]["store"]
    adv, bc_id = "7200000000000002001", "7100000000000001001"
    token, _ = _setup(app, client, adv, bc_id)
    with mock_tiktok._lock:
        mock_tiktok.STATE["identities"].append({"identity_id": "TTBC1001", "advertiser_id": adv, "identity_type": "BC_AUTH_TT",
                                                "display_name": "Kênh BC Hà Nội", "identity_authorized_bc_id": bc_id})
        before = len(mock_tiktok.STATE.get("tt_assigns") or [])
    res = client.post("/bulk/autofix", data={"csrf": token, "ids": adv}).get_json()
    assert res["fixed"] == 1
    assert len(mock_tiktok.STATE.get("tt_assigns") or []) == before, "đã liên kết sẵn thì không gọi assign"
    assert any(r["identity_id"] == "TTBC1001" for r in store.list_identities() if str(r.get("advertiser_id")) == adv)


def test_bc_without_tiktok_account_reports_clear_error(client, app):
    adv, bc_id = "7200000000000002001", "7100000000000001001"
    token, _ = _setup(app, client, adv, bc_id)
    with mock_tiktok._lock:
        mock_tiktok.STATE["bc_tt_accounts"] = []
    res = client.post("/bulk/autofix", data={"csrf": token, "ids": adv}).get_json()
    assert res["failed"] == 1
    assert "chưa có tài khoản TikTok" in json.dumps(res, ensure_ascii=False)


def test_event_select_marks_active_events(client, app):
    adv, bc_id = "7200000000000002001", "7100000000000001001"
    _setup(app, client, adv, bc_id)
    page = client.get("/campaigns/new").get_data(as_text=True)
    assert "af-evt-dot" in page and "is-inactive" in page


def test_pixel_added_on_tiktok_after_sync_is_seen_without_refresh(client, app):
    """Phản hồi 28/11: pixel thêm tay vào TKQC sau khi cài app thì app không nhận."""
    store = app.extensions["adflow"]["store"]
    adv, bc_id = "7200000000000002001", "7100000000000001001"
    token, _ = _setup(app, client, adv, bc_id)
    with mock_tiktok._lock:  # khách thêm pixel trên TikTok Ads Manager, chưa bấm Làm mới trong app
        mock_tiktok.STATE["pixels"].append({"pixel_id": "7399000000000000088", "pixel_code": "CMANUAL88", "pixel_name": "Pixel thêm tay",
                                            "bc_id": bc_id, "advertiser_id": adv, "events": []})
    html = client.get("/bulk-mapping").get_data(as_text=True)
    assert "Pixel thêm tay" in html or "7399000000000000088" in html
    assert any(p["pixel_id"] == "7399000000000000088" and adv in builder.pixel_links(p) for p in store.list_pixels())


def test_dedupe_keeps_numeric_pixel_and_merges_links():
    import app as appmod

    rows = [
        {"pixel_id": "CABC", "bc_id": "B1", "advertiser_id": "", "linked_advertiser_ids": ["A2"]},
        {"pixel_id": "123", "pixel_code": "CABC", "advertiser_id": "A1", "linked_advertiser_ids": ["A1"]},
        {"pixel_id": "999", "pixel_code": "COTHER", "advertiser_id": "A3"},
    ]
    out = appmod.dedupe_pixels(rows)
    assert [r["pixel_id"] for r in out] == ["123", "999"]
    assert out[0]["linked_advertiser_ids"] == ["A1", "A2"] and out[0]["bc_id"] == "B1"
