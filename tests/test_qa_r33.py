"""R33: host chuẩn hoá, và /stopall không bị ENABLE tới muộn ghi đè."""

import threading

from app import _stop_all
from appconfig import LIVE_API, LIVE_AUTH, SANDBOX_API, SANDBOX_AUTH, ConfigError, load_config
from tests.test_qa_r18 import _csrf
from tests.test_qa_r25 import A, _api, _launch, _names
from tiktok_api import TikTokAPI


def _bodies(camp, group, ad):
    return {
        "mode": "manual",
        "campaign": {"campaign_name": camp["campaign_name"], "operation_status": "ENABLE"},
        "adgroup": {"adgroup_name": group["adgroup_name"], "operation_status": "ENABLE"},
        "ad": {"ad_name": ad.get("ad_name") or "", "operation_status": "ENABLE"},
    }


def _off(api, camp, group, ad):
    api.campaign_status_update(A, [camp["campaign_id"]], "DISABLE")
    api.adgroup_status_update(A, [group["adgroup_id"]], "DISABLE")
    api.ad_status_update(A, [ad["ad_id"]], "DISABLE")


def _arm(store, job, camp, group, ad, protect=True):
    store.schedule_late_reconcile(
        "r25", A, job["id"], 0, "manual", _bodies(camp, group, ad),
        {"campaign_id": camp["campaign_id"], "adgroup_id": group["adgroup_id"], "ad_ids": [ad["ad_id"]]},
        True, 60,
    )
    if protect:
        store._write(
            "UPDATE late_reconcile SET protect_claim = 1, arm_enable = 1, next_at = '' WHERE version_id = ?",
            ("r25",),
        )


def test_emergency_stop_flashes_instead_of_500_on_an_unexpected_error(app, client, monkeypatch):
    from tiktok_api import TikTokAPI

    def boom(self, advertiser_id):
        raise RuntimeError("NETWORK BLOCKED")

    monkeypatch.setattr(TikTokAPI, "campaign_get", boom)
    page = client.post("/ai", data={"csrf": _csrf(client, "/ai"), "action": "emergency", "enabled": "1"}, follow_redirects=True)
    assert page.status_code == 200
    assert "Dừng khẩn cấp có lỗi" in page.get_data(as_text=True)
    assert "Method Not Allowed" not in page.get_data(as_text=True)
    assert app.extensions["adflow"]["store"].get_setting("launch_halt") == "1"


def test_mixed_case_host_is_normalised_before_use(monkeypatch, tmp_path):
    monkeypatch.setenv("ADFLOW_DATA", str(tmp_path))
    monkeypatch.setenv("ADFLOW_DB", str(tmp_path / "adflow.db"))
    monkeypatch.setenv("ADFLOW_MODE", "sandbox")
    monkeypatch.setenv("ADFLOW_API_BASE", "https://SANDBOX-ADS.TIKTOK.COM:443/open_api/v1.3")
    monkeypatch.setenv("ADFLOW_AUTH_BASE", "https://SANDBOX-ADS.TIKTOK.COM./portal/auth")
    config = load_config()
    assert config.api_base == SANDBOX_API.rstrip("/")
    assert config.auth_base == SANDBOX_AUTH.rstrip("/")
    assert TikTokAPI(config.api_base, "t")._url("/campaign/get/").startswith("https://sandbox-ads.tiktok.com/")
    monkeypatch.setenv("ADFLOW_AUTH_BASE", "https://user:secret@SANDBOX-ADS.TIKTOK.COM/portal/auth")
    try:
        load_config()
        raise AssertionError("userinfo phải từ chối")
    except ConfigError as exc:
        assert "userinfo" in str(exc)
    monkeypatch.setenv("ADFLOW_MODE", "live")
    monkeypatch.setenv("ADFLOW_API_BASE", "https://BUSINESS-API.TIKTOK.COM:443/open_api/v1.3")
    monkeypatch.setenv("ADFLOW_AUTH_BASE", "https://BUSINESS-API.TIKTOK.COM./portal/auth")
    live = load_config()
    assert live.api_base == LIVE_API.rstrip("/")
    assert live.auth_base == LIVE_AUTH.rstrip("/")


def test_stopall_between_scan_and_enable_is_not_overwritten(app):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    _off(api, camp, group, ad)
    store.update_job_status(job["id"], "cancelled")
    store.set_setting(f"job_cancel:{job['id']}", "1")
    _arm(store, job, camp, group, ad)
    runner = app.extensions["adflow"]["jobs"].runner
    original = runner._disable_marked
    started = threading.Event()
    release = threading.Event()

    def scanned(*args, **kwargs):
        result = original(*args, **kwargs)
        started.set()
        assert release.wait(3)
        return result

    def stopper():
        assert started.wait(3)
        _stop_all(lambda: _api(app, store), store)
        release.set()

    threading.Thread(target=stopper, daemon=True).start()
    runner._disable_marked = scanned
    try:
        app.extensions["adflow"]["jobs"].reconcile_late()
    finally:
        runner._disable_marked = original
        release.set()
    assert store.get_setting("launch_halt") == "1"
    assert _names(api)[0]["operation_status"] == "DISABLE"
    app.extensions["adflow"]["jobs"].reconcile_late()
    assert _names(api)[0]["operation_status"] == "DISABLE"


def test_stopall_before_each_enable_level_leaves_that_level_off(app):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    store.update_job_status(job["id"], "cancelled")
    store.set_setting(f"job_cancel:{job['id']}", "1")
    _arm(store, job, camp, group, ad)
    runner = app.extensions["adflow"]["jobs"].runner
    original = runner._set_operation

    def once(target: str):
        store.set_setting("launch_halt", "0")
        _off(api, camp, group, ad)
        store._write(
            "UPDATE late_reconcile SET protect_claim = 1, arm_enable = 1, next_at = '', phase = 'dense' WHERE version_id = ?",
            ("r25",),
        )
        fired = {"done": False}

        def wrapped(api_client, advertiser_id, kind, object_id, status, mode):
            if status == "ENABLE" and kind == target and not fired["done"]:
                fired["done"] = True
                _stop_all(lambda: _api(app, store), store)
            return original(api_client, advertiser_id, kind, object_id, status, mode)

        runner._set_operation = wrapped
        try:
            app.extensions["adflow"]["jobs"].reconcile_late()
        finally:
            runner._set_operation = original
        assert fired["done"]
        assert store.get_setting("launch_halt") == "1"
        fresh = _names(api)
        assert fresh[0]["operation_status"] == "DISABLE"
        if target == "campaign":
            assert fresh[1]["operation_status"] == "DISABLE"
            assert fresh[2]["operation_status"] == "DISABLE"
        elif target == "adgroup":
            assert fresh[1]["operation_status"] == "DISABLE"
        else:
            assert fresh[2]["operation_status"] == "DISABLE"
        app.extensions["adflow"]["jobs"].reconcile_late()
        assert _names(api)[0]["operation_status"] == "DISABLE"

    once("campaign")
    once("adgroup")
    once("ad")


def test_halt_stops_restore_and_a_later_sweep_turns_enable_off(app):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    assert camp["operation_status"] == "ENABLE"
    _arm(store, job, camp, group, ad, protect=False)
    store.set_setting("launch_halt", "1")
    app.extensions["adflow"]["jobs"].reconcile_late()
    assert _names(api)[0]["operation_status"] == "DISABLE"
    api.campaign_status_update(A, [camp["campaign_id"]], "ENABLE")
    store._write("UPDATE late_reconcile SET next_at = '', arm_enable = 1 WHERE version_id = ?", ("r25",))
    app.extensions["adflow"]["jobs"].reconcile_late()
    assert _names(api)[0]["operation_status"] == "DISABLE"
    app.extensions["adflow"]["jobs"].reconcile_late()
    assert _names(api)[0]["operation_status"] == "DISABLE"
