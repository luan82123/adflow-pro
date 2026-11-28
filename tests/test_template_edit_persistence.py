"""Edit an existing template through the same form used by the desktop app."""

import threading
from urllib.parse import urlsplit

import pytest
from werkzeug.serving import make_server

import builder
from tests.test_qa_r18 import MP4


@pytest.fixture(params=[("legacy", "TRAFFIC"), ("smart_plus", "WEB_CONVERSIONS")], ids=["manual", "smart-plus"])
def editor(app, request):
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    store = app.extensions["adflow"]["store"]
    media_id = store.add_media("old.mp4", len(MP4), "", "old-video", "video")
    cover_id = store.add_media("cover.jpg", 100, "", "old-cover", "image")
    template = builder.TemplateData({
        "mode": request.param[0],
        "objective": request.param[1],
        "campaign_name": "Old campaign",
        "videos": [str(media_id)],
        "video_id": "old-video",
        "cover_media": cover_id,
        "ad_texts": ["Old text"],
        "pixel_mode": "single",
        "pixel_id": store.list_pixels()[0]["pixel_id"],
    })
    template_id = store.save_template("Old template", template.as_dict())
    server = make_server("127.0.0.1", 0, app, threaded=True)
    base = f"http://127.0.0.1:{server.server_port}"
    app.extensions["adflow"]["config"].public_base = base
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page()
            page.goto(f"{base}/templates/{template_id}")
            yield page, store, template_id, base
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_save_existing_template_keeps_edits_after_reopening(editor):
    page, store, template_id, base = editor
    cover_id = store.get_template(template_id)["spec"]["cover_media"]
    page.locator('#tpl-name').fill("Edited template")
    page.locator('#f-campaign-name').fill("Edited campaign")
    page.locator('[name="budget_VND"]').fill("450000")
    page.locator('[data-tier-link="2"]').click()
    page.locator('#f-adgroup-name').fill("Edited group")
    page.locator('[data-tier-link="3"]').click()
    page.locator('#f-ad-name').fill("Edited ad")
    page.locator('#f-ad-texts').fill("Edited text")
    page.locator('#f-cta').select_option("SHOP_NOW")
    page.locator('#f-landing').fill("https://example.com/edited")
    page.locator('[data-level-btn="advanced"]').click()
    page.locator('#f-utm').fill("utm_campaign=edited")
    page.locator('[name="action"][value="save"]').click()
    page.wait_for_url(lambda url: urlsplit(url).path == "/templates")
    saved = store.get_template(template_id)
    assert len(store.list_templates()) == 1
    assert saved["name"] == "Edited template"
    assert saved["spec"]["campaign_name"] == "Edited campaign"
    assert saved["spec"]["budgets"]["VND"] == 450000
    assert saved["spec"]["ad_texts"] == ["Edited text"]
    assert saved["spec"]["cover_media"] == cover_id
    for field, value in {
        "adgroup_name": "Edited group", "ad_name": "Edited ad", "cta": "SHOP_NOW",
        "landing_url": "https://example.com/edited", "utm": "utm_campaign=edited",
    }.items():
        assert saved["spec"][field] == value
    page.get_by_role("link", name="Edited template", exact=True).click()
    assert page.locator('#f-campaign-name').input_value() == "Edited campaign"
    assert page.locator('[name="budget_VND"]').input_value() == "450000"
    assert page.locator('#f-ad-texts').input_value() == "Edited text"
    assert page.locator('[name="remove_cover"]').count() == 1
    assert page.locator('#f-cta').input_value() == "SHOP_NOW"
    assert page.locator('#f-landing').input_value() == "https://example.com/edited"
    assert page.locator('#f-utm').input_value() == "utm_campaign=edited"


@pytest.mark.parametrize("source", ["upload", "library"])
def test_new_video_replaces_the_video_used_by_existing_template(editor, source):
    page, store, template_id, base = editor
    page.locator('[data-tier-link="3"]').click()
    if source == "upload":
        page.locator('[name="new_videos"]').set_input_files({
            "name": "replacement.mp4", "mimeType": "video/mp4", "buffer": MP4,
        })
    else:
        media_id = store.add_media("replacement.mp4", len(MP4), "", "new-video", "video")
        page.reload()
        page.locator('[data-tier-link="3"]').click()
        page.locator('[name="library_video"]').select_option(str(media_id))
    page.locator('[name="action"][value="save"]').click()
    page.wait_for_url(lambda url: urlsplit(url).path == "/templates")
    saved = store.get_template(template_id)["spec"]
    assert saved["video_id"] != "old-video"
    chosen = store.get_media(int(saved["videos"][0]))
    assert chosen["filename"] == "replacement.mp4"
    assert builder.template_to_spec(saved)["ad"]["video_id"] == chosen["video_id"]
    assert builder.template_to_spec(saved)["ad"]["media_id"] == str(chosen["id"])
    assert any(row["filename"] == "old.mp4" for row in store.list_media())
    page.goto(f"{base}/templates/{template_id}")
    assert page.locator('[name="keep_videos"]').first.input_value() == str(chosen["id"])


def test_removing_cover_is_saved(editor):
    page, store, template_id, base = editor
    page.locator('[data-tier-link="3"]').click()
    page.locator('[name="remove_cover"]').check()
    page.locator('[name="action"][value="save"]').click()
    page.wait_for_url(lambda url: urlsplit(url).path == "/templates")
    assert store.get_template(template_id)["spec"]["cover_media"] is None
    page.goto(f"{base}/templates/{template_id}")
    assert page.locator('[name="remove_cover"]').count() == 0
