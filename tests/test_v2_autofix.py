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
    bc_pixel = {"pixel_id": "7399000000000000077", "name": "Pixel BC", "bc_id": bc_id, "advertiser_id": "", "linked_advertiser_ids": [], "events": []}
    store.replace_pixels(pixels + [bc_pixel])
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
    assert links and links[0]["pixel_id"] == bc_pixel["pixel_id"] and links[0]["advertiser_ids"] == [adv]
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
