"""29/11: bảng «Pixel thuộc BC nào» (chỉ đọc)."""


def test_table_shows_owner_bc_and_links(client, app):
    store = app.extensions["adflow"]["store"]
    bc = store.list_bcs()[0]
    adv = store.list_accounts()[0]
    store.replace_pixels(store.list_pixels() + [
        {"pixel_id": "7399000000000000101", "pixel_code": "COWN101", "name": "Pixel của BC", "bc_id": str(bc["bc_id"]),
         "advertiser_id": "", "linked_advertiser_ids": [str(adv["advertiser_id"])]},
        {"pixel_id": "7399000000000000102", "name": "Pixel riêng TK", "bc_id": "",
         "advertiser_id": str(adv["advertiser_id"]), "linked_advertiser_ids": [str(adv["advertiser_id"])]},
    ])
    html = client.get("/assets/pixel-owners").get_data(as_text=True)
    assert 'id="pixel-owners"' in html and "Pixel của BC" in html and "COWN101" in html
    assert (bc.get("name") or str(bc["bc_id"])) in html and str(adv["advertiser_id"]) in html
    assert "Pixel riêng TK" in html and "TKQC" in html
    only = client.get("/assets/pixel-owners?q=COWN101").get_data(as_text=True)
    assert "Pixel của BC" in only and "Pixel riêng TK" not in only
    other = client.get("/assets/pixel-owners?bc_id=9999").get_data(as_text=True)
    assert "Pixel của BC" not in other


def test_tab_visible_and_refresh_reads_tiktok(client, app):
    html = client.get("/assets/pixels").get_data(as_text=True)
    assert "Pixel thuộc BC" in html
    resp = client.get("/assets/pixel-owners?refresh=1")
    assert resp.status_code == 302
    assert "pixel" in client.get("/assets/pixel-owners").get_data(as_text=True).lower()
