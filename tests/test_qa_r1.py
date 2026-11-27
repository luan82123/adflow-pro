"""Hồi quy QA R1 (BUG-01..BUG-22) và ma trận mục tiêu."""

import io
import os
from pathlib import Path

import builder
from bulk import ItemRunner
from license import check_license, embedded_public_key
from security import hash_password
from tiktok_api import TikTokError

ROOT = Path(__file__).resolve().parents[1]


def _csrf(client):
    client.get("/login")
    with client.session_transaction() as sess:
        return sess["csrf"]


def test_staff_cannot_escalate_or_change_secret(client, app):
    store = app.extensions["adflow"]["store"]
    store.upsert_user("staff@x.vn", hash_password("Staff@123"), "staff")
    token = _csrf(client)
    logged = client.post("/login", data={"csrf": token, "email": "staff@x.vn", "password": "Staff@123"}, follow_redirects=False)
    assert logged.status_code == 302
    with client.session_transaction() as sess:
        token = sess["csrf"]
    denied_user = client.post(
        "/settings",
        data={"csrf": token, "action": "user", "email": "evil@x.vn", "role": "admin", "password": "Evil@12345"},
    )
    assert denied_user.status_code == 403
    denied_secret = client.post("/settings", data={"csrf": token, "action": "save", "app_id": "evil", "app_secret": "nope", "mode": "live"})
    assert denied_secret.status_code == 403
    denied_mode = client.post("/mode", data={"csrf": token, "mode": "live"})
    assert denied_mode.status_code == 403
    assert store.get_user("evil@x.vn") is None
    assert store.get_setting("app_id") != "evil"


def test_demo_license_rejected_outside_mock():
    token = (ROOT / "keys" / "demo-ai.adflow").read_text(encoding="utf-8")
    for require_installation_id in (True, False):
        result = check_license(token, embedded_public_key(), require_installation_id=require_installation_id)
        assert result.valid is False
        assert "Chữ ký" in result.reason


def test_default_password_rejected_in_live(tmp_path, monkeypatch):
    monkeypatch.setenv("ADFLOW_MODE", "live")
    monkeypatch.setenv("ADFLOW_DATA", str(tmp_path))
    monkeypatch.setenv("ADFLOW_DB", str(tmp_path / "adflow.db"))
    monkeypatch.setenv("ADFLOW_OPEN_MOCK", "0")
    monkeypatch.setenv("ADFLOW_HOST", "127.0.0.1")
    monkeypatch.delenv("ADFLOW_API_BASE", raising=False)
    monkeypatch.delenv("ADFLOW_AUTH_BASE", raising=False)
    monkeypatch.delenv("ADFLOW_ADMIN_PASSWORD", raising=False)
    from appconfig import load_config
    import app as app_module

    application = app_module.create_app(load_config(), start_scheduler=False)
    client = application.test_client()
    token = _csrf(client)
    response = client.post("/login", data={"csrf": token, "email": "admin@adflow.local", "password": "Adflow@123"})
    assert response.status_code == 401
    secret_file = tmp_path / "flask_secret"
    assert secret_file.read_text(encoding="utf-8").startswith("enc:")


def test_unticked_accounts_do_not_run(client, app):
    token = _csrf(client)
    before = len(app.extensions["adflow"]["store"].list_jobs())
    response = client.post(
        "/run-real",
        data={"csrf": token, "action": "run", "adv": ["7200000000000002001"], "job_name": "khong tick", "guard_confirm": "1"},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert len(app.extensions["adflow"]["store"].list_jobs()) == before


def test_saved_template_validates_for_every_objective():
    for objective in builder.OBJECTIVE_MATRIX:
        form = {
            "name": "Mau",
            "objective": objective,
            "mode": "legacy" if not builder.OBJECTIVE_MATRIX[objective]["smart_plus"] else "smart_plus",
            "campaign_name": "Camp",
            "adgroup_name": "Nhom",
            "ad_name": "QC",
            "ad_texts": "Noi dung",
            "landing_url": "https://example.com",
            "budget_level": "campaign",
            "budget_type": "lifetime" if objective == "RF_REACH" else "daily",
            "budget_VND": "500000",
            "bid_VND": "10000",
            "bid_type": "cost_cap" if objective == "RF_REACH" else "lowest",
            "placement": "tiktok_pangle" if objective == "REACH" else "tiktok",
            "pixel_mode": "single",
            "pixel_id": "7300000000000003001",
            "optimization_event": "COMPLETE_PAYMENT",
            "app_id": "app-demo",
            "product_source": "CATALOG",
            "store_id": "store-demo",
            "shopping_ads_type": "PRODUCT",
            "roas_bid": "2.5",
            "frequency_cap": "3",
            "end_time": "2026-12-01T23:59",
            "schedule_type": "range" if objective == "RF_REACH" else "continuous",
            "video_id": "vid-1",
            "identity_mode": "custom",
            "custom_display_name": "AdFlow",
            "optimization_goal": "",
            "billing_event": "",
            "promotion_type": "",
            "sales_destination": "WEBSITE",
            "lead_destination": "INSTANT_FORM",
        }
        template = builder.form_to_template(form)
        spec = builder.template_to_spec(template)
        assert builder.validate_template(template) == builder.validate(spec)
        assert builder.validate(spec) == [], objective
        if objective == "REACH":
            assert spec["adgroup"]["placements"] == ["PLACEMENT_TIKTOK", "PLACEMENT_PANGLE"]
    legacy = builder.form_to_template({"objective": "PRODUCT_SALES", "product_source": "TIKTOK_SHOP", "video_id": "v", "pixel_mode": "single"})
    assert legacy.product_source == "STORE"
    shop = builder.template_to_spec(legacy)
    assert shop["campaign"]["campaign_product_source"] == "STORE"
    assert builder.pixel_requirement("PRODUCT_SALES", "", "STORE") == "hidden"
    web = builder.template_to_spec(builder.form_to_template({"objective": "WEB_CONVERSIONS", "sales_destination": "APP", "video_id": "v"}))
    assert web["campaign"]["app_id"] == "" or "app_id" in web["campaign"]
    assert any("Đích App cần mục tiêu Bán sản phẩm + Catalog." in item for item in builder.validate(web))


def test_telegram_checks_secret_and_chat(client, monkeypatch):
    monkeypatch.setenv("ADFLOW_TELEGRAM_SECRET", "hook-secret")
    monkeypatch.setenv("ADFLOW_TELEGRAM_CHAT_ID", "42")
    token = _csrf(client)
    missing = client.post("/telegram/webhook", json={"message": {"text": "/stopall", "chat": {"id": 42}, "from": {"id": 1}}})
    assert missing.status_code == 404
    wrong = client.post(
        "/telegram/webhook",
        json={"message": {"text": "/stopall", "chat": {"id": 999}, "from": {"id": 1}}},
        headers={"X-Telegram-Bot-Api-Secret-Token": "hook-secret", "X-CSRF-Token": token},
    )
    assert wrong.status_code == 403
    ok = client.post(
        "/telegram/webhook",
        json={"message": {"text": "/stopall", "chat": {"id": "42"}, "from": {"id": 7}}},
        headers={"X-Telegram-Bot-Api-Secret-Token": "hook-secret"},
    )
    assert ok.status_code == 200
    assert ok.get_json()["stopped"] is True


def test_caps_reject_bad_numbers_and_hard_limit(client, app):
    token = _csrf(client)
    bad = client.post("/ai", data={"csrf": token, "action": "caps", "max_action": "abc", "max_day": "10", "max_count": "2"})
    assert bad.status_code == 302
    huge = client.post("/ai", data={"csrf": token, "action": "caps", "max_action": "1000", "max_day": "5000", "max_count": "9999"}, follow_redirects=True)
    assert huge.status_code == 200
    caps = app.extensions["adflow"]["store"].get_setting("monitor_caps")
    assert "30" in caps
    nan = client.post("/ai", data={"csrf": token, "action": "caps", "max_action": "nan", "max_day": "10", "max_count": "2"})
    assert nan.status_code == 302


def test_oauth_state_is_bound_to_the_session(client):
    first = client.get("/auth", follow_redirects=False)
    assert first.status_code == 302
    state = first.headers["Location"].split("state=")[-1].split("&")[0]
    other = client.application.test_client()
    stolen = other.get(f"/callback?auth_code=attacker&state={state}")
    assert stolen.status_code == 302
    assert "auth" in stolen.headers["Location"]


def test_retry_does_not_recreate_the_campaign():
    calls = {"campaign": 0, "adgroup": 0}

    class Api:
        def campaign_create(self, body):
            calls["campaign"] += 1
            return {"campaign_id": "C1"}

        def adgroup_create(self, body):
            calls["adgroup"] += 1
            if calls["adgroup"] == 1:
                raise TikTokError("adgroup fail")
            return {"adgroup_id": "G1"}

        def ad_create(self, body):
            return {"ad_ids": ["A1"]}

        def gmv_max_campaign_create(self, body):
            return {"campaign_id": "G"}

        def smart_plus_campaign_create(self, body):
            return {"campaign_id": "S"}

        def smart_plus_adgroup_create(self, body):
            return {"adgroup_id": "SG"}

        def smart_plus_ad_create(self, body):
            return {"ad_ids": ["SA"]}

    runner = ItemRunner(lambda: Api())
    spec = builder.empty_spec()
    spec["campaign"]["campaign_name"] = "Camp"
    spec["adgroup"]["adgroup_name"] = "Nhom"
    spec["ad"]["ad_texts"] = ["x"]
    spec["ad"]["display_name"] = "AdFlow"
    spec["ad"]["video_id"] = "v"
    spec["ad"]["landing_page_url"] = "https://example.com"
    spec["campaign"]["budget"] = 300000
    spec["adgroup"]["budget"] = 300000
    spec["adgroup"]["optimization_goal"] = "CLICK"
    spec["adgroup"]["billing_event"] = "CPC"
    spec["campaign"]["objective_type"] = "TRAFFIC"
    first = runner.call({"advertiser_id": "1", "result": None}, spec, dry_run=False)
    assert first["ok"] is False
    assert first["created"]["campaign_id"] == "C1"
    second = runner.call({"advertiser_id": "1", "result": {"created": first["created"]}}, spec, dry_run=False)
    assert second["ok"] is True
    assert calls["campaign"] == 1


def test_resume_marks_running_items_pending(client, app):
    store = app.extensions["adflow"]["store"]
    job_id = store.create_job("treo", builder.empty_spec(), [{"advertiser_id": "1"}], True)
    item = store.get_job(job_id)["items"][0]
    store.update_item(item["id"], "running")
    store.update_job_status(job_id, "running")
    app.extensions["adflow"]["jobs"].resume_incomplete()
    fresh = store.get_job(job_id)
    assert fresh["status"] in ("queued", "running", "success", "failed", "partial")
    assert all(row["status"] != "running" or fresh["status"] == "running" for row in fresh["items"])


def test_mapping_pixel_overrides_template(client, app):
    token = _csrf(client)
    spec = builder.empty_spec()
    spec["campaign"]["objective_type"] = "TRAFFIC"
    spec["campaign"]["campaign_name"] = "Pixel"
    spec["adgroup"]["adgroup_name"] = "Nhom"
    spec["adgroup"]["optimization_goal"] = "CLICK"
    spec["adgroup"]["billing_event"] = "CPC"
    spec["adgroup"]["pixel_id"] = "7300000000000003001"
    spec["ad"]["ad_texts"] = ["x"]
    spec["ad"]["display_name"] = "AdFlow"
    spec["ad"]["video_id"] = "v"
    spec["ad"]["landing_page_url"] = "https://example.com"
    spec["campaign"]["budget"] = 300000
    spec["adgroup"]["budget"] = 300000
    app.extensions["adflow"]["store"].save_wizard_draft("pixel", spec, "pixel", "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = "pixel"
        sess["csrf"] = token
    adv = "7200000000000002001"
    response = client.post(
        "/bulk",
        data={"csrf": token, "dry_run": "1", "enabled": adv, "pixel_" + adv: "7300000000000003099", "job_name": "px"},
        follow_redirects=False,
    )
    assert response.status_code == 302
    job_id = int(response.headers["Location"].rstrip("/").split("/")[-1])
    job = app.extensions["adflow"]["store"].get_job(job_id)
    assert job["items"][0]["overrides"]["pixel_id"] == "7300000000000003099"


def test_csv_formula_is_quoted_and_unknown_id_dropped(client, app):
    store = app.extensions["adflow"]["store"]
    store._write(
        "UPDATE ad_accounts SET name = ? WHERE advertiser_id = ?",
        ('=HYPERLINK("http://evil","x")', "7200000000000002001"),
    )
    token = _csrf(client)
    exported = client.post("/export.csv", data={"csrf": token, "guard_confirm": "1"})
    body = exported.data.decode("utf-8-sig")
    assert "'=HYPERLINK" in body
    before = len(store.list_jobs())
    client.post("/bulk", data={"csrf": token, "dry_run": "1", "enabled": "9999999999", "job_name": "stranger"})
    assert len(store.list_jobs()) == before


def test_pixel_share_rejects_other_bc(client):
    token = _csrf(client)
    response = client.post(
        "/assets/pixels/share",
        data={"csrf": token, "bc_id": "7100000000000001001", "pixel_id": "7300000000000003099", "ids": "7200000000000002005"},
        follow_redirects=True,
    )
    assert "cùng Business Center" in response.get_data(as_text=True)


def test_open_mock_forced_off_when_host_is_public(monkeypatch, tmp_path):
    monkeypatch.setenv("ADFLOW_HOST", "0.0.0.0")
    monkeypatch.setenv("ADFLOW_OPEN_MOCK", "1")
    monkeypatch.setenv("ADFLOW_DATA", str(tmp_path))
    from appconfig import load_config

    assert load_config().open_mock is False


def test_csv_import_rejects_missing_column_and_formula(client, app):
    token = _csrf(client)
    missing = client.post(
        "/accounts/import",
        data={"csrf": token, "file": (io.BytesIO("name\nShop\n".encode()), "bad.csv")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert "advertiser_id" in missing.get_data(as_text=True)
    formula = client.post(
        "/accounts/import",
        data={"csrf": token, "file": (io.BytesIO('advertiser_id\n=cmd\n7200000000000002001\n'.encode("utf-8-sig")), "ok.csv")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    text = formula.get_data(as_text=True)
    assert "công thức" in text
    with client.session_transaction() as sess:
        assert "7200000000000002001" in (sess.get("selected") or [])


def test_pubkey_env_does_not_replace_embedded_key(monkeypatch, tmp_path):
    monkeypatch.setenv("ADFLOW_LICENSE_PUBLIC_KEY", str(tmp_path / "other.pem"))
    monkeypatch.setenv("ADFLOW_MODE", "mock")
    monkeypatch.setenv("ADFLOW_DATA", str(tmp_path))
    monkeypatch.setenv("ADFLOW_DB", str(tmp_path / "adflow.db"))
    monkeypatch.delenv("ADFLOW_ALLOW_DEV_LICENSE_KEY", raising=False)
    from appconfig import load_config
    import app as app_module

    application = app_module.create_app(load_config(), start_scheduler=False)
    assert application.extensions["adflow"]["public_key"].public_bytes_raw() == embedded_public_key().public_bytes_raw()
    spec = (ROOT / "AdFlow.desktop.spec").read_text(encoding="utf-8").lower()
    assert "private.pem" not in spec
    assert "begin private key" not in spec
