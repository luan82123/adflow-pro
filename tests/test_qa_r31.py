"""R31: cửa sổ DISABLE không che ENABLE, không gọi API khi thiếu token, xác nhận đổi mode, lỗi mạng khi dán token."""

import logging
import socket
import urllib.error
import urllib.request

import app as app_module
from app import run_monitor_cycle
from bulk import ItemRunner
from license import LicenseResult
from tests.test_qa_r18 import _csrf, _spec
from tests.test_qa_r25 import A
from tests.test_sandbox import _as_admin
from tiktok_api import TikTokAPI, TikTokError, note_status_write, operation_status_of


def _allow_license(monkeypatch):
    monkeypatch.setattr(
        app_module,
        "check_license",
        lambda *args, **kwargs: LicenseResult(valid=True, tier="ai", features={"accounts", "oauth", "bulk", "wizard", "monitor", "asset_share"}),
    )


def _spy(monkeypatch, watch=()):
    """Chặn mạng. Ghi lại request không token, hoặc đúng token đang canh."""
    calls = []
    watched = set(watch)

    def boom(req, timeout=None):
        header = ""
        if hasattr(req, "header_items"):
            for key, value in req.header_items():
                if key.lower() == "access-token":
                    header = value
        if not header or header in watched:
            calls.append((header, getattr(req, "full_url", str(req))))
        raise urllib.error.URLError("không được gửi")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    return calls


def test_disable_window_does_not_hide_a_later_enable():
    runner = ItemRunner(lambda: None, None)
    bodies = {"mode": "", "campaign": {"campaign_name": "Dup"}, "adgroup": {}, "ad": {}}
    created = {"campaign_id": "KEEP", "adgroup_id": "", "ad_ids": []}

    def run(modify_time: str, object_id: str):
        note_status_write("campaign", [object_id], "DISABLE")
        sent = []

        class Api:
            def campaign_get(self, advertiser_id):
                return {
                    "list": [
                        {
                            "campaign_id": object_id,
                            "campaign_name": "Dup",
                            "advertiser_id": advertiser_id,
                            "operation_status": "ENABLE",
                            "modify_time": modify_time,
                        }
                    ]
                }

            def adgroup_get(self, advertiser_id):
                return {"list": []}

            def ad_get(self, advertiser_id):
                return {"list": []}

            def campaign_status_update(self, advertiser_id, ids, status):
                sent.append((list(ids), status))
                return {}

        row = {"campaign_id": object_id, "operation_status": "ENABLE", "modify_time": modify_time}
        assert operation_status_of(row) == "ENABLE"
        notes, still_live = runner._disable_marked(Api(), A, bodies, created)
        assert sent == [([object_id], "DISABLE")]
        assert any("ENABLE sau DISABLE" in note and modify_time in note for note in notes)
        assert still_live is False

    run("2000-01-01 00:00:00", "CAM-R31-OLD")
    run("2099-01-01 00:00:00", "CAM-R31-NEW")


def test_disable_is_not_masked_for_the_sixty_second_window(monkeypatch):
    monkeypatch.setattr("tiktok_api._status_lag", lambda: 60.0)
    note_status_write("campaign", ["CAM-R31-MASK"], "DISABLE")
    fresh = {"campaign_id": "CAM-R31-MASK", "operation_status": "ENABLE", "modify_time": "2099-01-01 00:00:00"}
    stale = {"campaign_id": "CAM-R31-MASK", "operation_status": " ENABLE ", "modify_time": "2000-01-01 00:00:00"}
    assert operation_status_of(fresh) == "ENABLE"
    assert operation_status_of(stale) == "ENABLE"


def test_bulk_call_does_not_request_video_endpoints_without_a_token(app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    store.clear_token()
    calls = []

    def boom(req, timeout=None):
        calls.append(getattr(req, "full_url", str(req)))
        raise urllib.error.URLError("không được gửi")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    spec = _spec("R31VID")
    spec["ad"]["video_id"] = "unbound-r31-video"
    result = app.extensions["adflow"]["jobs"].runner.call(
        {"advertiser_id": A, "overrides": {"_item_index": 0}},
        spec,
        dry_run=False,
    )
    assert result["ok"] is False
    assert any("Không gửi request" in err for err in result["errors"])
    assert not any("/file/video/ad/" in url for url in calls)


def test_unexpected_sync_errors_redirect_without_the_token(app, client, monkeypatch, caplog):
    _allow_license(monkeypatch)
    store = app.extensions["adflow"]["store"]
    config = app.extensions["adflow"]["config"]
    secret = store.read_token()
    assert secret

    def crash(self, *args, **kwargs):
        raise RuntimeError(f"blocker {secret}")

    monkeypatch.setattr(TikTokAPI, "bc_get", crash)
    with caplog.at_level(logging.ERROR, logger="adflow"):
        synced = client.post("/sync", data={"csrf": _csrf(client)}, follow_redirects=True)
    assert synced.status_code == 200
    assert "Đồng bộ thất bại" in synced.get_data(as_text=True)
    assert secret not in synced.get_data(as_text=True)
    assert secret not in caplog.text

    caplog.clear()
    store.add_rule(
        {"name": "r31boom", "metric": "cpa", "threshold": 0, "action": "notify_only", "action_percent": 0, "mode": "dry_run", "advertiser_id": A}
    )
    monkeypatch.setattr(TikTokAPI, "report_integrated", crash)
    with caplog.at_level(logging.ERROR, logger="adflow"):
        assert run_monitor_cycle(app, actor="scheduler") == []
    assert secret not in caplog.text
    assert any(row["action"] == "monitor_failed" and secret not in (row.get("detail") or "") for row in store.recent_audit(8))

    caplog.clear()
    monkeypatch.setattr(TikTokAPI, "bc_pixel_link_update", crash)
    linked = client.post(
        "/assets/pixels/link",
        data={"csrf": _csrf(client), "bc_id": "7100000000000001001", "pixel_id": "9", "advertiser_ids": A},
        follow_redirects=True,
    )
    assert linked.status_code == 200
    assert "Không cập nhật được liên kết pixel" in linked.get_data(as_text=True)
    assert secret not in linked.get_data(as_text=True)
    unlinked = client.post(
        "/assets/pixels/unlink",
        data={"csrf": _csrf(client), "bc_id": "7100000000000001001", "pixel_id": "9", "advertiser_id": A},
        follow_redirects=True,
    )
    assert unlinked.status_code == 200
    assert "Không gỡ được pixel" in unlinked.get_data(as_text=True)
    assert secret not in unlinked.get_data(as_text=True)

    config.mode = "sandbox"
    _as_admin(client, store)
    pasted = "sbx-runtime-secret"

    def sandbox_crash(self, *args, **kwargs):
        raise RuntimeError(f"blocker {pasted}")

    monkeypatch.setattr(TikTokAPI, "advertiser_info", sandbox_crash)
    with caplog.at_level(logging.ERROR, logger="adflow"):
        page = client.post(
            "/sandbox/token",
            data={"csrf": "sandbox-csrf", "access_token": pasted, "advertiser_ids": "111"},
            follow_redirects=True,
        )
    assert page.status_code == 200
    assert "Đã lưu token, đồng bộ thất bại" in page.get_data(as_text=True)
    assert pasted not in page.get_data(as_text=True)
    assert pasted not in caplog.text
    assert store.read_token("sandbox") == pasted

    client.get("/settings")
    config.mode = "mock"
    started = client.get("/auth", follow_redirects=False)
    state = started.headers["Location"].split("state=")[-1].split("&")[0]

    def exchange(self, app_id, app_secret, auth_code):
        return {"access_token": "oauth-runtime-secret", "advertiser_ids": ["1"], "scope": []}

    def oauth_crash(self, *args, **kwargs):
        raise RuntimeError("blocker oauth-runtime-secret")

    monkeypatch.setattr(TikTokAPI, "exchange_token", exchange)
    monkeypatch.setattr(TikTokAPI, "bc_get", oauth_crash)
    page = client.get(f"/callback?auth_code=abc&state={state}", follow_redirects=True)
    assert page.status_code == 200
    text = page.get_data(as_text=True)
    assert "Đồng bộ sau OAuth thất bại" in text
    assert "oauth-runtime-secret" not in text


def test_failed_disable_inside_the_window_stays_enable(monkeypatch):
    api = TikTokAPI("http://127.0.0.1:9/open_api/v1.3", "tok-r31")

    def boom(req, timeout=None):
        raise urllib.error.URLError("down")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    try:
        api.campaign_status_update(A, ["CAM-R31-FAIL"], "DISABLE")
        raise AssertionError("lệnh tắt phải lỗi")
    except TikTokError as exc:
        assert "tok-r31" not in str(exc)
    assert operation_status_of({"campaign_id": "CAM-R31-FAIL", "operation_status": "ENABLE", "modify_time": "2099-01-01 00:00:00"}) == "ENABLE"

    note_status_write("campaign", ["CAM-R31-STUCK"], "DISABLE")

    class Api:
        def campaign_get(self, advertiser_id):
            return {"list": [{"campaign_id": "CAM-R31-STUCK", "campaign_name": "Dup", "operation_status": "ENABLE", "modify_time": "2099-06-01 00:00:00"}]}

        def adgroup_get(self, advertiser_id):
            return {"list": []}

        def ad_get(self, advertiser_id):
            return {"list": []}

        def campaign_status_update(self, advertiser_id, ids, status):
            raise TikTokError("tắt lỗi")

    notes, still_live = ItemRunner(lambda: None, None)._disable_marked(
        Api(),
        A,
        {"mode": "", "campaign": {"campaign_name": "Dup"}, "adgroup": {}, "ad": {}},
        {"campaign_id": "KEEP", "adgroup_id": "", "ad_ids": []},
    )
    assert still_live is True
    assert any("Không tắt được" in note for note in notes)
    assert operation_status_of({"campaign_id": "CAM-R31-STUCK", "operation_status": "ENABLE"}) == "ENABLE"


def test_empty_token_sends_nothing_on_stopall_monitor_sweep_bulk_and_late(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]
    jobs = app.extensions["adflow"]["jobs"]
    assert store.list_accounts()
    store.clear_token()
    calls = _spy(monkeypatch)
    store.add_rule(
        {"name": "r31", "metric": "cpa", "threshold": 0, "action": "pause_campaign", "action_percent": 0, "mode": "full_auto", "advertiser_id": A}
    )
    assert run_monitor_cycle(app) == []
    spec = _spec("R31")
    job_id = store.create_job("R31", spec, [{"advertiser_id": A, "overrides": {"_item_index": 0}}], False, launch_version="r31")
    jobs.run_inline(job_id, confirmed=True)
    store.schedule_late_reconcile("r31", A, job_id, 0, "manual", {"mode": "", "campaign": {"campaign_name": "R31"}, "adgroup": {}, "ad": {}}, {}, False, 60)
    jobs.reconcile_late()
    jobs.runner._sweep_extras(jobs.runner.api_factory(), A, {"mode": "", "campaign": {"campaign_name": "R31"}, "adgroup": {}, "ad": {}}, {})
    direct = TikTokAPI(app.extensions["adflow"]["config"].api_base, "")
    try:
        direct.campaign_get(A)
        raise AssertionError("client rỗng phải từ chối")
    except TikTokError as exc:
        assert "Không gửi request" in str(exc)
    page = client.post("/ai", data={"csrf": _csrf(client, "/ai"), "action": "emergency", "enabled": "1"}, follow_redirects=True)
    assert page.status_code == 200
    assert "Chưa kết nối" in page.get_data(as_text=True)
    assert store.get_setting("launch_halt") == "1"
    assert calls == []


def test_emergency_with_the_other_modes_token_redirects(app, client, monkeypatch):
    _allow_license(monkeypatch)
    store = app.extensions["adflow"]["store"]
    config = app.extensions["adflow"]["config"]
    client.get("/settings")
    store.clear_token()
    store.save_token("sandbox-secret", ["111"], "sandbox")
    config.mode = "sandbox"
    switched = client.post("/mode", data={"csrf": _csrf(client), "app_mode": "live", "confirm": "1"}, follow_redirects=True)
    assert switched.status_code == 200
    assert config.mode == "live"
    calls = _spy(monkeypatch, watch={"sandbox-secret"})
    page = client.post("/ai", data={"csrf": _csrf(client, "/ai"), "action": "emergency", "enabled": "1"}, follow_redirects=True)
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert "Không gửi request" in body
    assert "sandbox-secret" not in body
    assert store.get_setting("launch_halt") == "1"
    assert calls == []


def test_mode_switch_requires_confirm_on_the_server(app, client):
    config = app.extensions["adflow"]["config"]
    client.get("/settings")
    html = client.get("/settings").get_data(as_text=True)
    assert 'data-mode="mock"' in html
    assert "cur==='sandbox'" in html
    assert "cur==='live'" in html
    assert "=== 'SANDBOX'" not in html
    assert "=== 'LIVE'" not in html
    config.mode = "sandbox"
    page = client.get("/settings").get_data(as_text=True)
    assert 'data-mode="sandbox"' in page
    denied = client.post("/mode", data={"csrf": _csrf(client), "app_mode": "live"}, follow_redirects=True)
    assert denied.status_code == 200
    assert config.mode == "sandbox"
    assert "Cần xác nhận" in denied.get_data(as_text=True)
    saved = client.post("/settings", data={"csrf": _csrf(client), "action": "save", "mode": "live"}, follow_redirects=True)
    assert config.mode == "sandbox"
    assert "Cần xác nhận" in saved.get_data(as_text=True)
    allowed = client.post("/mode", data={"csrf": _csrf(client), "app_mode": "live", "confirm": "1"}, follow_redirects=False)
    assert allowed.status_code == 302
    assert config.mode == "live"


def test_sandbox_token_sync_failure_is_a_redirect(app, client, monkeypatch):
    config = app.extensions["adflow"]["config"]
    store = app.extensions["adflow"]["store"]
    config.mode = "sandbox"
    _as_admin(client, store)
    secret = "sbx-secret-khong-lo"

    def boom(req, timeout=None):
        raise urllib.error.URLError(f"timed out {secret}")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    page = client.post(
        "/sandbox/token",
        data={"csrf": "sandbox-csrf", "access_token": secret, "advertiser_ids": "111"},
        follow_redirects=True,
    )
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert "Đã lưu token, đồng bộ thất bại" in body
    assert secret not in body
    assert store.read_token("sandbox") == secret


def test_network_errors_become_tiktok_errors_without_the_token(monkeypatch):
    api = TikTokAPI("http://127.0.0.1:9/open_api/v1.3", "super-secret-token")
    samples = (
        urllib.error.URLError("down super-secret-token"),
        socket.timeout("super-secret-token"),
        OSError("super-secret-token"),
    )
    for exc in samples:
        def boom(req, timeout=None, exc=exc):
            raise exc

        monkeypatch.setattr(urllib.request, "urlopen", boom)
        try:
            api.advertiser_info(["111"])
            raise AssertionError("phải lỗi")
        except TikTokError as err:
            assert isinstance(err, TikTokError)
            assert "super-secret-token" not in str(err)
            assert "Không kết nối được TikTok API" in str(err)


def test_sync_and_oauth_callback_survive_a_network_error(app, client, monkeypatch):
    def boom(req, timeout=None):
        raise urllib.error.URLError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    synced = client.post("/sync", data={"csrf": _csrf(client)}, follow_redirects=True)
    assert synced.status_code == 200
    assert "Không kết nối được TikTok API" in synced.get_data(as_text=True)
    store = app.extensions["adflow"]["store"]
    store.add_rule(
        {"name": "r31net", "metric": "cpa", "threshold": 0, "action": "notify_only", "action_percent": 0, "mode": "dry_run", "advertiser_id": A}
    )
    assert run_monitor_cycle(app, actor="scheduler") == []
    assert any(row["action"] == "monitor_failed" for row in store.recent_audit(8))
    started = client.get("/auth", follow_redirects=False)
    state = started.headers["Location"].split("state=")[-1].split("&")[0]

    def exchange(self, app_id, secret, auth_code):
        return {"access_token": "oauth-secret-token", "advertiser_ids": ["1"], "scope": []}

    monkeypatch.setattr(TikTokAPI, "exchange_token", exchange)

    def boom_with_secret(req, timeout=None):
        raise urllib.error.URLError("oauth-secret-token timed out")

    monkeypatch.setattr(urllib.request, "urlopen", boom_with_secret)
    page = client.get(f"/callback?auth_code=abc&state={state}", follow_redirects=True)
    assert page.status_code == 200
    text = page.get_data(as_text=True)
    assert "oauth-secret-token" not in text
    assert "Đồng bộ sau OAuth thất bại" in text
