"""28/11 21:01: trang Liên kết tự động — pixel→TKQC, kênh→TKQC, người dùng→kênh, người dùng→TKQC."""
import builder
import mock_tiktok


def _csrf(client):
    client.get("/settings")
    with client.session_transaction() as sess:
        return sess["csrf"]


BC = "7100000000000001001"
ADV = "7200000000000002001"


def _seed_member():
    with mock_tiktok._lock:
        mock_tiktok.STATE["members"].append({"bc_id": BC, "user_id": "U900", "user_email": "nv@agency.vn", "user_name": "Nhân viên A", "user_role": "STANDARD"})


def test_page_lists_bc_assets(client, app):
    _seed_member()
    html = client.get(f"/assets/auto-link?bc_id={BC}").get_data(as_text=True)
    assert "Liên kết tự động" in html and "Nhân viên A" in html and "TTBC1001" in html and ADV in html
    assert "TikTok không cho làm việc này qua API" in html  # pixel → người dùng


def test_run_links_everything(client, app):
    _seed_member()
    token = _csrf(client)
    store = app.extensions["adflow"]["store"]
    with mock_tiktok._lock:
        mock_tiktok.STATE["pixels"].append({"pixel_id": "7399000000000000055", "pixel_code": "CAUTO55", "pixel_name": "Pixel tự động",
                                            "bc_id": BC, "advertiser_id": "", "events": []})
    store.replace_pixels(store.list_pixels() + [{"pixel_id": "CAUTO55", "name": "Pixel tự động", "bc_id": BC, "advertiser_id": "", "linked_advertiser_ids": []}])
    data = {
        "csrf": token, "bc_id": BC, "user_id": ["U900"], "pixel_id": ["CAUTO55"], "channel_id": ["TTBC1001"], "advertiser_id": [ADV],
        "action": ["pixel_account", "channel_account", "user_channel", "user_account"], "tt_role": "ads", "advertiser_role": "OPERATOR",
    }
    html = client.post("/assets/auto-link", data=data).get_data(as_text=True)
    assert "4/4 liên kết thành công" in html, html[html.find("Kết quả"):html.find("Kết quả") + 600]
    assigns = mock_tiktok.STATE["assignments"]
    assert any(a["asset_type"] == "TT_ACCOUNT" and a["user_id"] == "U900" and a["tt_account_roles"] == ["POST", "PUBLISH_VIDEO_ADS_ONLY"] for a in assigns)
    assert any(a["asset_type"] == "ADVERTISER" and a["asset_id"] == ADV and a["advertiser_role"] == "OPERATOR" for a in assigns)
    assert {"bc_id": BC, "asset_id": "TTBC1001", "advertiser_id": ADV} in mock_tiktok.STATE["tt_assigns"]
    # Pixel đã liên kết và app đọc lại được ID số; kênh BC có trong danh tính của TK.
    assert any(p["pixel_id"] == "7399000000000000055" and ADV in builder.pixel_links(p) for p in store.list_pixels())
    assert any(r["identity_id"] == "TTBC1001" and str(r["advertiser_id"]) == ADV for r in store.list_identities())


def test_errors_are_reported_per_pair(client, app):
    token = _csrf(client)
    html = client.post("/assets/auto-link", data={
        "csrf": token, "bc_id": BC, "channel_id": ["KHONGCO"], "advertiser_id": [ADV], "action": ["channel_account"],
    }).get_data(as_text=True)
    assert "0/1 liên kết thành công" in html and "Lỗi" in html
