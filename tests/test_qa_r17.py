"""QA R17: dừng khẩn không được tạo tiếp, CSRF wizard, và payload web/GMV."""

import os
import time
from html.parser import HTMLParser

import pytest

import builder
from security import hash_password
from tiktok_api import TikTokAPI, TikTokError

A = "7200000000000002001"


def _csrf(client, path="/accounts"):
    client.get(path)
    with client.session_transaction() as sess:
        return sess["csrf"]


def _spec(name: str) -> dict:
    spec = builder.empty_spec()
    spec["campaign"]["campaign_name"] = name
    spec["campaign"]["operation_status"] = "ENABLE"
    spec["campaign"]["objective_type"] = "TRAFFIC"
    spec["adgroup"]["adgroup_name"] = "Nhom"
    spec["ad"]["ad_texts"] = ["x"]
    spec["ad"]["display_name"] = "AdFlow"
    spec["ad"]["identity_type"] = "CUSTOMIZED_USER"
    spec["ad"]["video_id"] = "v"
    spec["ad"]["landing_page_url"] = "https://example.com"
    spec["campaign"]["budget"] = 300000
    spec["adgroup"]["budget"] = 300000
    return spec


def _wait(store, job_id: int, want: str = ""):
    deadline = time.time() + 8
    while time.time() < deadline:
        job = store.get_job(job_id)
        if want:
            if job and job["status"] == want:
                return job
        elif job and job["status"] in ("success", "failed", "partial", "stopped", "cancelled"):
            return job
        time.sleep(0.05)
    return store.get_job(job_id)


def _api(app, store):
    return TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())


def _campaigns(app, store, name: str) -> list[dict]:
    rows = _api(app, store).campaign_get(A).get("list") or []
    return [row for row in rows if str(row.get("campaign_name") or "").startswith(name + " #")]


class _Forms(HTMLParser):
    def __init__(self):
        super().__init__()
        self.forms = []
        self._form = None

    def handle_starttag(self, tag, attrs):
        data = dict(attrs)
        if tag == "form":
            self._form = {"method": (data.get("method") or "get").lower(), "id": data.get("id") or "", "csrf": False}
            self.forms.append(self._form)
        elif tag == "input" and self._form is not None and data.get("name") in ("csrf", "csrf_token"):
            self._form["csrf"] = bool(data.get("value"))

    def handle_endtag(self, tag):
        if tag == "form":
            self._form = None


def test_stopall_blocks_resume_until_an_admin_clears_it(client, app, monkeypatch):
    monkeypatch.setenv("ADFLOW_TELEGRAM_SECRET", "hook-secret")
    monkeypatch.setenv("ADFLOW_TELEGRAM_CHAT_ID", "42")
    store = app.extensions["adflow"]["store"]
    jobs = app.extensions["adflow"]["jobs"]
    token = _csrf(client)
    name = "R17STOP FAIL"
    store.save_wizard_draft(name, _spec(name), name, "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = name
        sess["csrf"] = token
    dry = client.post("/bulk", data={"csrf": token, "enabled": A, "dry_run": "1"}, follow_redirects=False)
    dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, dry_id)["status"] == "success"
    real = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    real_id = int(real.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, real_id)["status"] == "failed"
    assert _campaigns(app, store, name) == []
    store._write("UPDATE job_items SET status = 'pending', error = NULL WHERE job_id = ?", (real_id,))
    stopped = client.post(
        "/telegram/webhook",
        headers={"X-Telegram-Bot-Api-Secret-Token": "hook-secret"},
        json={"message": {"text": "/stopall", "chat": {"id": "42"}, "from": {"id": 7}}},
    )
    assert stopped.status_code == 200
    assert store.get_setting("launch_halt") == "1"
    jobs.resume_incomplete()
    time.sleep(0.4)
    stuck = store.get_job(real_id)
    assert stuck["items"][0]["status"] == "pending"
    assert stuck["status"] != "success"
    assert _campaigns(app, store, name) == []
    page = client.get("/jobs").get_data(as_text=True)
    assert "Bỏ chặn tạo chiến dịch" in page
    assert 'name="csrf"' in page

    staff = app.test_client()
    store.upsert_user("staff17@x.vn", hash_password("Staff@123"), "staff")
    staff_token = _csrf(staff, "/login")
    staff.post("/login", data={"csrf": staff_token, "email": "staff17@x.vn", "password": "Staff@123"})
    staff_token = _csrf(staff, "/jobs")
    denied = staff.post("/jobs/launch-halt/clear", data={"csrf": staff_token})
    assert denied.status_code == 403
    assert store.get_setting("launch_halt") == "1"

    assert client.post("/jobs/launch-halt/clear", data={}).status_code == 400
    cleared = client.post("/jobs/launch-halt/clear", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert cleared.status_code == 200
    assert store.get_setting("launch_halt") == "0"
    audits = store._all("SELECT action FROM audit_log WHERE action = 'launch_halt_clear'")
    assert audits
    done = _wait(store, real_id, "success")
    assert done["status"] == "success"
    created = _campaigns(app, store, name)
    assert len(created) == 1
    assert created[0]["operation_status"] == "ENABLE"


def test_halted_create_does_not_send_an_enabled_campaign(app):
    store = app.extensions["adflow"]["store"]
    spec = _spec("R17HOLD")
    before = len(_api(app, store).campaign_get(A).get("list") or [])
    result = app.extensions["adflow"]["jobs"].runner.call(
        {"advertiser_id": A, "overrides": {"_item_index": 0}},
        spec,
        dry_run=False,
        on_halt=lambda: True,
    )
    assert result.get("halted") is True
    assert result["payloads"]["campaign"]["operation_status"] == "DISABLE"
    assert result["payloads"]["adgroup"]["operation_status"] == "DISABLE"
    after = len(_api(app, store).campaign_get(A).get("list") or [])
    assert after == before


def test_cancel_stops_a_queued_job_from_resuming(client, app):
    store = app.extensions["adflow"]["store"]
    spec = _spec("R17CANCEL")
    job_id = store.create_job("R17CANCEL", spec, [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False)
    token = _csrf(client)
    page = client.get(f"/jobs/{job_id}").get_data(as_text=True)
    assert ">Huỷ</button>" in page
    client.post(f"/jobs/{job_id}/cancel", data={"csrf": token, "guard_confirm": "1"})
    assert store.get_setting(f"job_cancel:{job_id}") == "1"
    assert store.get_job(job_id)["status"] == "cancelled"
    app.extensions["adflow"]["jobs"].resume_incomplete()
    time.sleep(0.3)
    assert store.get_job(job_id)["status"] == "cancelled"
    assert _campaigns(app, store, "R17CANCEL") == []


def test_same_job_claim_is_success_and_other_job_is_not(client, app):
    store = app.extensions["adflow"]["store"]
    jobs = app.extensions["adflow"]["jobs"]
    token = _csrf(client)
    name = "R17SAME"
    store.save_wizard_draft(name, _spec(name), name, "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = name
        sess["csrf"] = token
    dry = client.post("/bulk", data={"csrf": token, "enabled": A, "dry_run": "1"}, follow_redirects=False)
    dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, dry_id)["status"] == "success"
    real = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    real_id = int(real.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, real_id)["status"] == "success"
    assert len(_campaigns(app, store, name)) == 1
    version = store.get_setting(f"job_version:{real_id}")
    store._write("UPDATE jobs SET status = 'failed' WHERE id = ?", (real_id,))
    store._write("UPDATE job_items SET status = 'pending', error = NULL WHERE job_id = ?", (real_id,))
    jobs.resume_incomplete()
    again = _wait(store, real_id, "success")
    assert again["items"][0]["status"] == "success"
    assert "lượt khác" not in (again["items"][0]["error"] or "")
    assert len(_campaigns(app, store, name)) == 1

    store._write(
        "UPDATE launch_claims SET job_id = ? WHERE version_id = ? AND advertiser_id = ?",
        (999999, version, A),
    )
    store._write("UPDATE jobs SET status = 'failed' WHERE id = ?", (real_id,))
    store._write("UPDATE job_items SET status = 'pending', error = NULL WHERE job_id = ?", (real_id,))
    jobs.resume_incomplete()
    deadline = time.time() + 8
    stolen = store.get_job(real_id)
    while time.time() < deadline:
        stolen = store.get_job(real_id)
        if stolen["items"][0]["status"] == "success" and "Đã tạo ở lượt" in (stolen["items"][0].get("error") or ""):
            break
        time.sleep(0.05)
    assert stolen["items"][0]["status"] == "success"
    assert "Đã tạo ở lượt #999999" in (stolen["items"][0]["error"] or "")
    assert len(_campaigns(app, store, name)) == 1


def test_wizard_post_forms_render_a_csrf_field(client):
    page = client.get("/wizard").get_data(as_text=True)
    parser = _Forms()
    parser.feed(page)
    posts = [form for form in parser.forms if form["method"] == "post"]
    assert posts
    assert all(form["csrf"] for form in posts)
    assert any(form["id"] == "tpl-form" for form in posts)
    with client.session_transaction() as sess:
        token = sess["csrf"]
    assert f'name="csrf" value="{token}"' in page
    assert "Ký tự có dấu, Hán/Nhật/Hàn và emoji tính 2" in page
    assert "502" in page


def _web_form(destination: str, app_id: str = "app-demo-android") -> dict:
    return {
        "name": "Web",
        "objective": "WEB_CONVERSIONS",
        "campaign_name": "Web",
        "adgroup_name": "Nhom",
        "ad_name": "QC",
        "ad_texts": "Noi dung",
        "landing_url": "https://example.com",
        "budget_level": "campaign",
        "budget_type": "daily",
        "budget_VND": "500000",
        "bid_type": "lowest",
        "placement": "tiktok",
        "pixel_mode": "single",
        "pixel_id": "7300000000000003001",
        "optimization_event": "COMPLETE_PAYMENT",
        "app_id": app_id,
        "video_id": "vid-1",
        "identity_mode": "custom",
        "custom_display_name": "AdFlow",
        "optimization_goal": "CONVERT",
        "billing_event": "OCPM",
        "sales_destination": destination,
    }


def test_web_app_destination_saves_and_web_and_app_sends_app_config():
    app_dest = builder.template_to_spec(builder.form_to_template(_web_form("APP")))
    assert app_dest["adgroup"]["promotion_type"] == "APP_ANDROID"
    assert app_dest["adgroup"]["app_id"] == "app-demo-android"
    assert any("Đích App cần mục tiêu Bán sản phẩm + Catalog." in item for item in builder.validate(app_dest))

    both = builder.template_to_spec(builder.form_to_template(_web_form("WEB_AND_APP")))
    assert any("Đích Web và App chưa được bật." in item for item in builder.validate(both))

    site = builder.template_to_spec(builder.form_to_template(_web_form("WEBSITE", "should-drop")))
    site_body = builder.payloads(A, site)
    assert "app_id" not in site_body["adgroup"]
    assert "app_config" not in site_body["adgroup"]


def test_gmv_hidden_fields_are_whitelisted():
    live = builder.template_to_spec(
        builder.form_to_template(
            {
                "objective": "GMV_MAX",
                "campaign_name": "Live",
                "shopping_ads_type": "LIVE",
                "store_id": "store-demo",
                "roas_bid": "2.5",
                "identity_id": "TT2001",
                "budget_VND": "500000",
                "product_specific_type": "CUSTOMIZED_PRODUCTS",
                "deep_bid_type": "VO_HIGHEST_VALUE",
            }
        )
    )
    assert live["campaign"]["deep_bid_type"] == "VO_MIN_ROAS"
    assert live["campaign"]["product_specific_type"] == ""
    live_body = builder.payloads(A, live)
    assert "product_specific_type" not in live_body["campaign"]
    assert live_body["campaign"]["deep_bid_type"] == "VO_MIN_ROAS"
    assert live_body["campaign"]["optimization_goal"] == "VALUE"

    product = builder.empty_spec()
    product["campaign"]["objective_type"] = "GMV_MAX"
    product["campaign"]["shopping_ads_type"] = "PRODUCT"
    product["campaign"]["product_specific_type"] = "CUSTOMIZED_PRODUCTS"
    product["campaign"]["deep_bid_type"] = "BID_TYPE_NO_BID"
    product["campaign"]["store_id"] = "store-demo"
    product["campaign"]["roas_bid"] = 2
    product["campaign"]["campaign_name"] = "Hang"
    body = builder.payloads(A, product)
    assert body["campaign"]["product_specific_type"] == "ALL"
    assert "item_group_ids" not in body["campaign"]
    assert body["campaign"]["deep_bid_type"] == "VO_MIN_ROAS"


def test_mock_request_id_cache_expires(app, monkeypatch):
    if os.environ.get("ADFLOW_MOCK_DEDUPE", "1") == "0":
        pytest.skip("mock dedupe is off")
    monkeypatch.setenv("ADFLOW_MOCK_REQUEST_TTL", "0.3")
    store = app.extensions["adflow"]["store"]
    api = _api(app, store)
    body = {
        "advertiser_id": A,
        "campaign_name": "TTL",
        "objective_type": "TRAFFIC",
        "request_id": "r17-ttl",
    }
    first = api.campaign_create(body)
    second = api.campaign_create(dict(body))
    assert first["campaign_id"] == second["campaign_id"]
    time.sleep(0.45)
    third = api.campaign_create(dict(body))
    assert third["campaign_id"] != first["campaign_id"]
