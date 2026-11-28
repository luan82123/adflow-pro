"""Lỗi thật V1 28/11: mẫu Thu thập khách hàng tiềm năng (web) dùng pixel không thuộc 10 TKQC → 10/10 «Bị chặn:
pixel của mẫu (…) không thuộc TK này», trang không có cột Pixel và không có cách sửa tại chỗ."""
import re

import builder


def _csrf(client):
    client.get("/settings")
    with client.session_transaction() as sess:
        return sess["csrf"]


def _lead_draft(app, pixel_id):
    spec = builder.empty_spec()
    spec["campaign"]["objective_type"] = "LEAD_GENERATION"
    spec["campaign"]["campaign_name"] = "Lead"
    spec["adgroup"]["promotion_target_type"] = "EXTERNAL_WEBSITE"
    spec["adgroup"]["pixel_id"] = pixel_id
    spec["adgroup"]["adgroup_name"] = "Nhom"
    spec["ad"]["ad_texts"] = ["x"]
    spec["ad"]["landing_page_url"] = "https://example.com"
    app.extensions["adflow"]["store"].save_wizard_draft("lead", spec, "lead", "admin@adflow.local")


def test_lead_gen_mapping_shows_pixel_column_and_offers_bc_share(client, app):
    store = app.extensions["adflow"]["store"]
    accounts = store.list_accounts()
    bc_id = next(str(a.get("bc_id")) for a in accounts if a.get("bc_id"))
    members = [a["advertiser_id"] for a in accounts if str(a.get("bc_id")) == bc_id][:3]
    pixels = [p for p in store.list_pixels() if not set(p.get("linked_advertiser_ids") or []) & set(members) and str(p.get("advertiser_id") or "") not in members]
    shared = {"pixel_id": "7399000000000000001", "pixel_code": "CKUMELOVE01", "name": "KUME lOVE tiktok", "bc_id": bc_id, "advertiser_id": "", "linked_advertiser_ids": [], "events": []}
    import pytest as _pytest
    from tiktok_api import TikTokAPI as _API

    _empty = _pytest.MonkeyPatch()
    _empty.setattr(_API, "pixel_list", lambda self, adv, *a, **k: {"pixels": []})  # TikTok: các TK này thật sự chưa có pixel
    store.replace_pixels(pixels + [shared])
    _lead_draft(app, shared["pixel_id"])
    token = _csrf(client)
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = "lead"
        sess["selected"] = members
        sess["csrf"] = token
    html = client.get("/bulk-mapping").get_data(as_text=True)
    assert "không thuộc TK này" in html
    assert "<th>Pixel</th>" in html  # trước đây chỉ hiện với Chuyển đổi trên web
    assert 'id="pixel-share-btn"' in html and "KUME lOVE tiktok" in html
    ids = re.search(r'data-ids="([^"]+)"', html).group(1).split(",")
    assert sorted(ids) == sorted(members)

    calls = []
    from tiktok_api import TikTokAPI

    def link(self, body):
        calls.append(body)
        return {}

    import pytest

    mp = pytest.MonkeyPatch()
    mp.setattr(TikTokAPI, "bc_pixel_link_update", link)
    try:
        done = client.post("/wizard/share-pixel", data={"csrf": token, "pixel_id": shared["pixel_id"], "bc_id": bc_id, "ids": ",".join(ids)})
    finally:
        mp.undo()
    assert done.get_json()["ok"] is True
    assert calls and calls[0]["relation_status"] == "LINK"
    assert calls[0]["pixel_code"] == "CKUMELOVE01" and "pixel_id" not in calls[0]
    after = client.get("/bulk-mapping").get_data(as_text=True)
    assert "không thuộc TK này" not in after
    assert 'id="pixel-share-btn"' not in after
    _empty.undo()
