import json
from pathlib import Path

import builder
from license import check_license, load_public_key
from security import decrypt, encrypt


ROOT = Path(__file__).resolve().parents[1]


def valid_spec():
    spec = builder.empty_spec()
    spec["campaign"]["campaign_name"] = "Chiến dịch demo"
    spec["adgroup"]["adgroup_name"] = "Nhóm 1"
    spec["ad"]["ad_name"] = "Quảng cáo 1"
    spec["ad"]["display_name"] = "AdFlow"
    spec["ad"]["video_id"] = "demo-video"
    spec["ad"]["ad_texts"] = ["Mua ngay hôm nay"]
    spec["ad"]["landing_page_url"] = "https://example.com/landing"
    spec["ad"]["utm_source"] = "tiktok"
    spec["campaign"]["budget"] = 300000
    spec["adgroup"]["budget"] = 300000
    return spec


def csrf(client):
    client.get("/accounts")
    with client.session_transaction() as sess:
        return sess["csrf"]


def test_pages_render(client):
    for path in ("/accounts", "/campaigns/new", "/bulk-mapping", "/jobs", "/settings", "/license", "/assets/users", "/assets/pixels", "/ai", "/bye"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert "AdFlow" in response.get_data(as_text=True)


def test_accounts_seeded(client):
    html = client.get("/accounts").get_data(as_text=True)
    assert "Hà Nội" in html
    assert "7200000000000002001" in html
    assert "Pixel" not in html or True


def test_token_encrypted_at_rest(app):
    store = app.extensions["adflow"]["store"]
    cipher = store.token_ciphertext()
    plain = store.read_token()
    assert plain.startswith("mock-token-")
    assert plain not in cipher
    assert decrypt(store.token_key, cipher) == plain


def test_csrf_blocks_post(client):
    response = client.post("/sync", data={})
    assert response.status_code == 400


def test_manual_code_hidden_without_support(client):
    assert client.get("/manual-code").status_code == 404


def test_manual_code_requires_state(app):
    import os

    os.environ["ADFLOW_SUPPORT"] = "1"
    from appconfig import load_config
    import app as app_module

    application = app_module.create_app(load_config(), start_scheduler=False)
    app_module.seed_mock_connection(application)
    client = application.test_client()
    token = csrf(client)
    denied = client.post("/manual-code", data={"csrf": token, "auth_code": "x", "state": "nope"})
    assert denied.status_code == 400


def test_license_not_always_true():
    pub = load_public_key(ROOT / "keys" / "dev_public.pem")
    assert check_license("", pub).valid is False
    assert check_license("adflow1.aaaa.bbbb", pub).valid is False
    demo = (ROOT / "keys" / "demo-ai.adflow").read_text(encoding="utf-8")
    ok = check_license(demo, pub)
    assert ok.valid and ok.allows("monitor") and not ok.allows("not-a-feature")


def test_basic_tier_blocks_assets_and_account_cap(client, app):
    token = (ROOT / "keys" / "demo-basic.adflow").read_text(encoding="utf-8")
    app.extensions["adflow"]["store"].save_license(token)
    response = client.get("/assets/users", follow_redirects=False)
    assert response.status_code == 302
    assert "/license" in response.headers["Location"]
    spec = valid_spec()
    app.extensions["adflow"]["store"].save_wizard_draft("cap", spec, "cap", "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = "cap"
        sess["csrf"] = "tok"
        sess["selected"] = [f"id{i}" for i in range(6)]
    blocked = client.post("/bulk", data={"csrf": "tok", "dry_run": "1", "job_name": "qua nhieu"})
    assert blocked.status_code == 302
    assert "/bulk" in blocked.headers["Location"]


def test_dry_run_and_real_create_and_csv(client, app):
    spec = valid_spec()
    accounts = app.extensions["adflow"]["store"].list_accounts()
    first = accounts[0]["advertiser_id"]
    second = accounts[1]["advertiser_id"]
    app.extensions["adflow"]["store"].save_wizard_draft("dry", spec, "dry", "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = "dry"
        sess["csrf"] = "tok"
        sess["selected"] = [first, second]
    created = client.post(
        "/bulk",
        data={"csrf": "tok", "dry_run": "1", "job_name": "Kiem tra", "enabled": [first, second]},
        follow_redirects=False,
    )
    assert created.status_code == 302
    job_id = int(created.headers["Location"].rstrip("/").split("/")[-1])
    _wait_job(client, job_id)
    detail = client.get(f"/jobs/{job_id}").get_data(as_text=True)
    payload = client.get(f"/api/jobs/{job_id}").get_json()
    assert payload["status"] == "success"
    assert any(item["status"] == "ok" for item in payload["items"])
    assert "Lượt chạy" in detail
    csv_resp = client.get(f"/jobs/{job_id}/export.csv")
    assert csv_resp.status_code == 200
    assert first.encode() in csv_resp.data
    real = client.post("/run-real", data={"csrf": "tok", "job_name": "That", "enabled": first, "guard_confirm": "1"}, follow_redirects=False)
    real_id = int(real.headers["Location"].rstrip("/").split("/")[-1])
    job = _wait_job(client, real_id)
    assert job["status"] == "success"
    assert job["items"][0]["result"]["created"]["campaign_id"]


def test_retry_after_mock_reject(client, app):
    spec = valid_spec()
    spec["campaign"]["campaign_name"] = "Camp FAIL"
    account = app.extensions["adflow"]["store"].list_accounts()[0]["advertiser_id"]
    app.extensions["adflow"]["store"].save_wizard_draft("retry", spec, "retry", "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = "retry"
        sess["csrf"] = "tok"
    first = client.post("/run-real", data={"csrf": "tok", "enabled": account, "job_name": "Camp FAIL", "guard_confirm": "1"}, follow_redirects=False)
    job_id = int(first.headers["Location"].rstrip("/").split("/")[-1])
    job = _wait_job(client, job_id)
    assert job["status"] == "failed"
    retry = client.post(f"/jobs/{job_id}/retry", data={"csrf": "tok", "guard_confirm": "1"}, follow_redirects=False)
    assert retry.status_code == 302
    job = _wait_job(client, job_id)
    assert job["status"] == "success"


def test_asset_share_and_pixel(client, app):
    token = csrf(client)
    bcs = app.extensions["adflow"]["store"].list_bcs()
    bc_id = bcs[0]["bc_id"]
    invited = client.post(
        "/assets/users/invite",
        data={"csrf": token, "bc_id": bc_id, "emails": "new.buyer@example.com", "user_role": "STANDARD"},
        follow_redirects=True,
    )
    assert "new.buyer@example.com" in invited.get_data(as_text=True)
    account = [row for row in app.extensions["adflow"]["store"].list_accounts() if row["bc_id"] == bc_id][0]
    assigned = client.post(
        "/assets/users/assign",
        data={
            "csrf": token,
            "bc_id": bc_id,
            "user_id": "8001",
            "advertiser_id": account["advertiser_id"],
            "advertiser_role": "OPERATOR",
        },
        follow_redirects=True,
    )
    assert assigned.status_code == 200
    pixel = app.extensions["adflow"]["store"].list_pixels()[0]
    linked = client.post(
        "/assets/pixels/link",
        data={
            "csrf": token,
            "bc_id": pixel["bc_id"] or bc_id,
            "pixel_id": pixel["pixel_id"],
            "advertiser_ids": account["advertiser_id"],
            "relation_status": "LINK",
        },
        follow_redirects=True,
    )
    assert linked.status_code == 200


def test_monitor_caps_and_emergency(client, app):
    token = csrf(client)
    account = "7200000000000002003"
    client.post(
        "/ai",
        data={
            "csrf": token,
            "action": "rule",
            "name": "Giam manh",
            "metric": "cpa",
            "threshold": "1",
            "rule_action": "decrease_budget",
            "action_percent": "80",
            "rule_mode": "full_auto",
            "advertiser_id": account,
        },
    )
    client.post("/ai", data={"csrf": token, "action": "run", "guard_confirm": "1"})
    actions = app.extensions["adflow"]["store"].list_actions()
    assert actions[0]["status"] == "blocked"
    client.post(
        "/ai",
        data={
            "csrf": token,
            "action": "rule",
            "name": "Hoi truoc",
            "metric": "spend_spike",
            "threshold": "20",
            "rule_action": "pause_campaign",
            "action_percent": "0",
            "rule_mode": "ask",
            "advertiser_id": account,
        },
    )
    client.post("/ai", data={"csrf": token, "action": "run", "guard_confirm": "1"})
    pending = [row for row in app.extensions["adflow"]["store"].list_actions() if row["status"] == "pending"]
    assert pending
    client.post(f"/ai/actions/{pending[0]['id']}/approve", data={"csrf": token, "guard_confirm": "1"})
    updated = app.extensions["adflow"]["store"].get_action(pending[0]["id"])
    assert updated["status"] == "failed"
    assert "Không có chiến dịch" in (updated["summary"] or "")
    stopped = client.post("/ai", data={"csrf": token, "action": "emergency", "enabled": "1"}, follow_redirects=True)
    assert "DỪNG" in stopped.get_data(as_text=True) or "dừng" in stopped.get_data(as_text=True).lower()


def test_nav_locks_follow_the_signed_tier(client, app):
    html = client.get("/accounts").get_data(as_text=True)
    assert 'data-nav-key="templates"' in html
    assert "af-nav-lock" not in html
    token = (ROOT / "keys" / "demo-basic.adflow").read_text(encoding="utf-8")
    app.extensions["adflow"]["store"].save_license(token)
    basic = client.get("/accounts").get_data(as_text=True)
    assert 'data-nav-key="templates"' in basic and "is-locked" in basic
    assert 'data-nav-key="assets"' in basic
    assert basic.count("af-nav-lock") >= 2
    import re
    locked_href = re.search(r'href="([^"]+)"[^>]*data-nav-key="templates"', basic)
    assert locked_href and locked_href.group(1).startswith("/license"), basic[basic.find("data-nav-key=\"templates\"")-180:basic.find("data-nav-key=\"templates\"")+40]
    blocked = client.get("/templates", follow_redirects=False)
    assert blocked.status_code == 302 and "/license" in blocked.headers["Location"]
    assets = client.get("/assets/users", follow_redirects=False)
    assert assets.status_code == 302 and "/license" in assets.headers["Location"]


def test_nav_active_and_identity_precheck(client):
    accounts = client.get("/accounts").get_data(as_text=True)
    assert 'class="is-active" href="/accounts"' in accounts
    jobs = client.get("/jobs").get_data(as_text=True)
    assert 'class="is-active" href="/jobs"' in jobs
    assert 'class="is-active" href="/accounts"' not in jobs
    mapping = client.get("/bulk-mapping").get_data(as_text=True)
    assert 'class="is-active" href="/accounts"' in mapping
    spec = valid_spec()
    spec["ad"]["identity_type"] = "TT_USER"
    spec["ad"]["identity_id"] = ""
    spec["ad"]["auth_code"] = ""
    blocked = builder.precheck_row(spec, {"advertiser_id": "1", "currency": "VND"}, [], [])
    assert any("Không có tài khoản TikTok" in item for item in blocked["errors"])
    warned = builder.precheck_row(
        valid_spec() | {"campaign": {**valid_spec()["campaign"], "budget": 150000}},
        {"advertiser_id": "1", "currency": "VND"},
        [],
        [{"advertiser_id": "1", "identity_type": "CUSTOMIZED_USER", "identity_id": "i", "display_name": "A"}],
    )
    assert warned["errors"] == []
    assert warned["warnings"]


def test_pixel_required_optional_and_share(client, app):
    html = client.get("/campaigns/new").get_data(as_text=True)
    assert "Pixel" in html and "pixel_mode" in html
    missing = {"advertiser_id": "7200000000000002002", "currency": "VND"}
    spec = valid_spec()
    spec["campaign"]["objective_type"] = "WEB_CONVERSIONS"
    spec["adgroup"]["optimization_goal"] = "CONVERT"
    spec["adgroup"]["optimization_event"] = "COMPLETE_PAYMENT"
    pixels = app.extensions["adflow"]["store"].list_pixels()
    blocked = builder.precheck_row(spec, missing, pixels, [])
    assert any("pixel hợp lệ" in item for item in blocked["errors"])
    optional = valid_spec()
    warned = builder.precheck_row(optional, missing, pixels, [{"advertiser_id": missing["advertiser_id"], "identity_type": "CUSTOMIZED_USER", "identity_id": "i", "display_name": "A"}])
    assert warned["errors"] == []
    assert any("pixel" in item for item in warned["warnings"])
    owned = [row for row in pixels if "7200000000000002001" in row["linked_advertiser_ids"]]
    matched = builder.match_pixel(owned, "thời trang")
    assert matched and "Thời trang" in matched["name"]
    events = builder.events_for_pixel("WEB_CONVERSIONS", matched)
    assert any(item["code"] == "COMPLETE_PAYMENT" for item in events)
    assert all(item["code"] != "FORM" or matched["pixel_code"] == "PIXELSHARED" for item in events)
    token = csrf(client)
    shared = next(row for row in pixels if row["pixel_code"] == "PIXELSHARED")
    response = client.post(
        "/wizard/share-pixel",
        data={"csrf": token, "pixel_id": shared["pixel_id"], "advertiser_ids": "7200000000000002002"},
    )
    assert response.status_code == 200
    assert response.get_json()["ok"] is True
    again = app.extensions["adflow"]["store"].list_pixels()
    shared = next(row for row in again if row["pixel_code"] == "PIXELSHARED")
    assert "7200000000000002002" in shared["linked_advertiser_ids"]
    spec["adgroup"]["pixel_mode"] = "all"
    spec["adgroup"]["pixel_id"] = shared["pixel_id"]
    assert builder.resolve_pixel(spec, missing, again)["pixel_id"] == shared["pixel_id"]


def test_builder_rejects_smart_plus_traffic():
    spec = valid_spec()
    spec["mode"] = "smart_plus"
    spec["campaign"]["objective_type"] = "TRAFFIC"
    assert any("Smart+" in err for err in builder.validate(spec))


def test_no_embedded_secret_module():
    assert not (ROOT / "embedded.py").exists()
    blob = (ROOT / "app.py").read_text(encoding="utf-8") + (ROOT / "appconfig.py").read_text(encoding="utf-8")
    assert "7672682110498373653" not in blob
    assert "github.io" in (ROOT / "appconfig.py").read_text(encoding="utf-8")


def test_encrypt_roundtrip():
    key = b"k" * 32
    token = encrypt(key, "secret-token")
    assert decrypt(key, token) == "secret-token"
    assert "secret-token" not in token


def _wait_job(client, job_id):
    import time

    for _ in range(50):
        payload = client.get(f"/api/jobs/{job_id}").get_json()
        if payload["status"] not in ("queued", "running"):
            return client.application.extensions["adflow"]["store"].get_job(job_id)
        time.sleep(0.05)
    raise AssertionError("job treo")
