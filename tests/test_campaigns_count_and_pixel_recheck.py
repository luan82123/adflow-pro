"""Hai lỗi mock sau Tạo thật. Chỉ mock. Không đụng cổng tiền."""

import re

from tiktok_api import TikTokAPI

from tests.test_taothat_rc import _open_mapping, _save_template

USD = "7200000000000002010"
VND = "7200000000000002006"
HCM = "7200000000000002003"
PIXEL_HCM = "7300000000000003002"
PIXEL_SHARED = "7300000000000003999"


def _api(app):
    store = app.extensions["adflow"]["store"]
    return store, TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())


def _create_pair(api, advertiser, name):
    campaign_id = api.campaign_create(
        {
            "advertiser_id": advertiser,
            "campaign_name": name,
            "objective_type": "WEB_CONVERSIONS",
            "operation_status": "DISABLE",
            "budget_mode": "BUDGET_MODE_INFINITE",
        }
    )["campaign_id"]
    adgroup_id = api.adgroup_create(
        {
            "advertiser_id": advertiser,
            "campaign_id": campaign_id,
            "adgroup_name": name + " nhom",
            "operation_status": "DISABLE",
            "budget": 500000,
            "budget_mode": "BUDGET_MODE_DAY",
        }
    )["adgroup_id"]
    return campaign_id, adgroup_id


def _tab_count(html: str, level: str) -> int:
    match = re.search(
        rf'data-level-tab="{level}"[\s\S]*?<span class="af-tab-count">(\d+)</span>',
        html,
    )
    assert match, html[html.find("af-tabs") : html.find("af-tabs") + 800]
    return int(match.group(1))


def test_campaigns_page_counts_adgroups_without_opening_that_tab(client, app):
    """Nhóm vừa tạo trên mock phải hiện ở số tab, ngay từ trang Chiến dịch.

    campaigns_context chỉ đồng bộ đúng level đang mở, rồi đếm campaign_cache.
    Tab kia chưa được đọc nên số là 0 dù adgroup/get đã có nhóm.
    """
    _store, api = _api(app)
    _usd_campaign, usd_group = _create_pair(api, USD, "USD web")
    _vnd_campaign, vnd_group = _create_pair(api, VND, "VND web")
    assert usd_group in {row["adgroup_id"] for row in api.adgroup_get(USD)["list"]}
    assert vnd_group in {row["adgroup_id"] for row in api.adgroup_get(VND)["list"]}

    page = client.get("/campaigns?refresh=1").get_data(as_text=True)
    assert _tab_count(page, "adgroup") >= 2

    groups = client.get("/campaigns?refresh=1&level=adgroup").get_data(as_text=True)
    assert usd_group in groups
    assert vnd_group in groups
    assert _tab_count(groups, "adgroup") >= 2


def test_hcm_block_follows_the_pixel_and_event_the_user_picks(client, app):
    """Pixel Web HCM không bắn COMPLETE_PAYMENT nên dòng bị chặn đúng.

    JS fill() đổi <select name=event_*> sang SHOPPING và ghi «Đã đổi thành»,
    nhưng badge «Bị chặn» là HTML của precheck lúc tải trang. Đổi pixel hoặc
    sự kiện không gọi lại server, và nháp không lưu override. Kiểm tra phải
    đọc lựa chọn hiện tại bằng resolve_pixel_event, không đổi pixel giúp.
    """
    store = app.extensions["adflow"]["store"]
    tid = _save_template(store, video_id="v", identity_mode="tiktok")
    token, html = _open_mapping(client, store, tid, [HCM])
    assert "Sự kiện tối ưu không thuộc pixel đã chọn." in html
    assert "Bị chặn" in html
    assert 'id="event_7200000000000002003"' in html
    assert 'data-selected="COMPLETE_PAYMENT"' in html
    assert "Đã đổi thành" not in html

    def check(pixel, event):
        response = client.post(
            "/bulk/row-check",
            data={
                "csrf": token,
                "advertiser_id": HCM,
                "pixel_id": pixel,
                "event": event,
            },
        )
        assert response.status_code == 200, response.status_code
        return response.get_json()

    shopping = check(PIXEL_HCM, "SHOPPING")
    assert shopping["blocked"] is False
    assert shopping["errors"] == []

    still = check(PIXEL_HCM, "COMPLETE_PAYMENT")
    assert still["blocked"] is True
    assert still["errors"] == ["Sự kiện tối ưu không thuộc pixel đã chọn."]

    shared = check(PIXEL_SHARED, "COMPLETE_PAYMENT")
    assert shared["blocked"] is False
    assert shared["pixel_id"] == PIXEL_SHARED

    with client.session_transaction() as sess:
        draft_id = sess["wizard_draft_id"]
    draft = store.get_wizard_draft(draft_id)["spec"]
    assert draft["adgroup"]["optimization_event"] == "COMPLETE_PAYMENT"
    assert draft["adgroup"].get("pixel_by_account", {}).get(HCM, "") == ""


def test_browser_keeps_the_event_until_the_user_picks_and_then_unblocks(app):
    """JS không được đổi sự kiện gửi đi. Chọn SHOPPING thì server gỡ «Bị chặn»."""
    import threading

    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server

    store = app.extensions["adflow"]["store"]
    tid = _save_template(store, video_id="v", identity_mode="tiktok")
    server = make_server("127.0.0.1", 0, app, threaded=True)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    app.extensions["adflow"]["config"].public_base = base
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page()
            page.goto(base + "/accounts", wait_until="domcontentloaded")
            csrf = page.locator('input[name="csrf"]').first.input_value()
            page.evaluate(
                """async ({csrf, tid, adv}) => {
                    const body = new URLSearchParams();
                    body.set('csrf', csrf);
                    body.set('template_id', String(tid));
                    body.append('ids', adv);
                    const response = await fetch('/bulk_mapping', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/x-www-form-urlencoded'},
                        body,
                    });
                    if (!response.ok) throw new Error('mapping ' + response.status);
                }""",
                {"csrf": csrf, "tid": tid, "adv": HCM},
            )
            page.goto(base + "/bulk_mapping", wait_until="networkidle")
            event = page.locator("#event_" + HCM)
            assert event.input_value() == "COMPLETE_PAYMENT"
            assert "Đã đổi thành" not in page.content()
            note = page.locator("#event_note_" + HCM)
            assert note.is_visible()
            assert "Hãy chọn" in note.inner_text()
            assert page.locator("tr[data-adv='" + HCM + "']").get_attribute("data-blocked") == "1"

            event.select_option("SHOPPING")
            page.wait_for_function(
                "adv => document.querySelector('tr[data-adv=\"' + adv + '\"]').dataset.blocked === '0'",
                arg=HCM,
            )
            assert page.locator("tr[data-adv='" + HCM + "'] .inc-chk").is_checked()
            assert event.input_value() == "SHOPPING"

            event.select_option("COMPLETE_PAYMENT")
            page.wait_for_function(
                "adv => document.querySelector('tr[data-adv=\"' + adv + '\"]').dataset.blocked === '1'",
                arg=HCM,
            )
            assert not page.locator("tr[data-adv='" + HCM + "'] .inc-chk").is_checked()
            browser.close()
    finally:
        server.shutdown()
