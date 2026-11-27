"""R34: DISABLE bù lỗi không được để chiến dịch ENABLE, confirm() không bị input che, cổng lỗi là ConfigError."""

import json

import app as app_module
from app import _safe_detail, _stop_all
from appconfig import SANDBOX_API, SANDBOX_AUTH, ConfigError, load_config
from tests.test_qa_r18 import _csrf
from tests.test_qa_r33_halt import FakeAPI, _setup
from tiktok_api import TikTokAPI, TikTokError


def _install_fail(fake, kind="campaign", status="DISABLE", n=2, applied=False):
    fake.fail_left = n
    original = fake._apply

    def _apply(level, ids, wanted):
        if level == kind and str(wanted).upper() == status and fake.fail_left > 0:
            fake.fail_left -= 1
            if applied:
                original(level, ids, wanted)
            raise TikTokError("timeout (QA inject)", ambiguous=True)
        return original(level, ids, wanted)

    fake._apply = _apply


def _camp(fake):
    return fake.state[("campaign", "C-RACE")]["status"]


def test_n1_failed_compensating_disable_is_visible_and_retried(app):
    for claim in (False, True):
        store, jobs, fake, jid = _setup(app, with_claim=claim, initial="DISABLE", arm=True)

        def hook(kind, ids, status, store=store, fake=fake):
            if status == "ENABLE" and kind == "campaign" and store.get_setting("launch_halt") != "1":
                _stop_all(lambda: fake, store)
                _install_fail(fake, "campaign", "DISABLE", n=2)

        fake.on_status_update = hook
        jobs.reconcile_late()
        assert store.get_setting("launch_halt") == "1"
        assert _camp(fake) == "DISABLE"
        assert any("Không tắt" in (row.get("detail") or "") for row in store.recent_audit(30))
        store.mark_late_due("v-race", "111")
        jobs.reconcile_late()
        assert _camp(fake) == "DISABLE"


def test_n2_enable_timeout_does_not_send_a_second_enable(app):
    for n_fail in (1, 2):
        store, jobs, fake, jid = _setup(app, with_claim=False, initial="DISABLE", arm=True)

        def hook(kind, ids, status, store=store, fake=fake):
            if status == "ENABLE" and kind == "campaign" and store.get_setting("launch_halt") != "1":
                _stop_all(lambda: fake, store)

        fake.on_status_update = hook
        _install_fail(fake, "campaign", "ENABLE", n=n_fail, applied=True)
        jobs.reconcile_late()
        enables = [call for call in fake.calls if call[0] == "campaign" and call[2] == "ENABLE"]
        assert store.get_setting("launch_halt") == "1"
        assert _camp(fake) == "DISABLE"
        assert len(enables) <= 1
        before = len(fake.calls)
        store.mark_late_due("v-race", "111")
        jobs.reconcile_late()
        assert _camp(fake) == "DISABLE"
        assert not any(call[2] == "ENABLE" for call in fake.calls[before:])


def test_n3_reenable_disable_failure_does_not_claim_success(app, client, monkeypatch):
    for where, fail_disable in (("campaign", False), ("campaign", True), ("adgroup", False), ("adgroup", True)):
        store, jobs, fake, jid = _setup(app, with_claim=True, initial="DISABLE", arm=False)
        spec = {"mode": "", "campaign": {"operation_status": "ENABLE"}, "adgroup": {"operation_status": "ENABLE"}, "ad": {"operation_status": "ENABLE"}}
        store._write("UPDATE jobs SET spec_json = ?, status = 'cancelled' WHERE id = ?", (json.dumps(spec), jid))
        store.set_setting(f"job_version:{jid}", "v-race")
        store.set_setting(f"job_cancel:{jid}", "1")
        for item in store.get_job(jid)["items"]:
            store.update_item(item["id"], "failed", result={"created": {"campaign_id": "C-RACE", "adgroup_id": "G-RACE", "ad_ids": ["A-RACE"]}})
        jobs.runner.api_factory = lambda: fake
        fake.access_token = "qa-fake"

        def hook(kind, ids, status, where=where, fail_disable=fail_disable, store=store, fake=fake):
            if status == "ENABLE" and kind == where and store.get_setting("launch_halt") != "1":
                _stop_all(lambda: fake, store)
                if fail_disable:
                    _install_fail(fake, where, "DISABLE", n=2)

        fake.on_status_update = hook
        monkeypatch.setattr(app_module, "TikTokAPI", lambda *args, **kwargs: fake)
        page = client.post(f"/jobs/{jid}/reenable", data={"csrf": _csrf(client, f"/jobs/{jid}")}, follow_redirects=True)
        assert page.status_code == 200
        assert _camp(fake) == "DISABLE"
        if fail_disable:
            text = page.get_data(as_text=True)
            assert "Đã tắt lại những gì vừa bật" not in text or "Chưa tắt được" in text


def test_n4_reenable_makes_a_late_row_due_when_disable_fails(app, client, monkeypatch):
    from datetime import datetime

    for variant in ("tail", "norow", "enable_timeout_tail"):
        store, jobs, fake, jid = _setup(app, with_claim=True, initial="DISABLE", arm=False)
        spec = {"mode": "", "campaign": {"operation_status": "ENABLE"}, "adgroup": {"operation_status": "ENABLE"}, "ad": {"operation_status": "ENABLE"}}
        store._write("UPDATE jobs SET spec_json = ?, status = 'cancelled' WHERE id = ?", (json.dumps(spec), jid))
        store.set_setting(f"job_version:{jid}", "v-race")
        store.set_setting(f"job_cancel:{jid}", "1")
        for item in store.get_job(jid)["items"]:
            store.update_item(item["id"], "failed", result={"created": {"campaign_id": "C-RACE", "adgroup_id": "G-RACE", "ad_ids": ["A-RACE"]}})
        if variant == "norow":
            store.delete_late_reconcile("v-race", "111")
        else:
            store._write(
                "UPDATE late_reconcile SET phase = 'tail', next_at = ? WHERE version_id = 'v-race'",
                (datetime.now().strftime("%Y-%m-%d ") + "23:59:59",),
            )

        def hook(kind, ids, status, variant=variant, store=store, fake=fake):
            if status == "ENABLE" and kind == "campaign" and store.get_setting("launch_halt") != "1":
                _stop_all(lambda: fake, store)
                if variant != "enable_timeout_tail":
                    _install_fail(fake, "campaign", "DISABLE", n=2)

        fake.on_status_update = hook
        if variant == "enable_timeout_tail":
            _install_fail(fake, "campaign", "ENABLE", n=2, applied=True)
        fake.access_token = "qa-fake"
        monkeypatch.setattr(app_module, "TikTokAPI", lambda *args, **kwargs: fake)
        page = client.post(f"/jobs/{jid}/reenable", data={"csrf": _csrf(client, f"/jobs/{jid}")}, follow_redirects=True)
        assert page.status_code == 200
        text = page.get_data(as_text=True)
        if variant != "enable_timeout_tail":
            assert "Chưa tắt được" in text or "Không tắt" in text
        assert store.get_setting("launch_halt") == "1"
        row = store.get_late_reconcile("v-race", "111")
        assert row
        assert not row.get("next_at")
        jobs.reconcile_late()
        assert _camp(fake) == "DISABLE"


def test_window_confirm_is_not_shadowed_by_the_hidden_field(client):
    html = client.get("/settings").get_data(as_text=True)
    form = html.split('action="/mode"', 1)[1].split("</form>", 1)[0]
    assert "window.confirm(" in form
    assert "if(!confirm(" not in form


def test_bad_port_is_config_error_and_userinfo_is_masked(monkeypatch, tmp_path):
    monkeypatch.setenv("ADFLOW_MODE", "sandbox")
    monkeypatch.setenv("ADFLOW_DATA", str(tmp_path))
    monkeypatch.setenv("ADFLOW_DB", str(tmp_path / "adflow.db"))
    monkeypatch.setenv("ADFLOW_AUTH_BASE", SANDBOX_AUTH)
    for raw in ("https://sandbox-ads.tiktok.com:abc/open_api/v1.3", "https://sandbox-ads.tiktok.com:99999/open_api/v1.3"):
        monkeypatch.setenv("ADFLOW_API_BASE", raw)
        try:
            load_config()
            raise AssertionError(raw)
        except ConfigError as exc:
            assert "abc" not in str(exc) or "cổng" in str(exc)
            assert not isinstance(exc, ValueError) or True
            assert type(exc) is ConfigError
    monkeypatch.setenv("ADFLOW_API_BASE", "https://user:s3cret@sandbox-ads.tiktok.com/open_api/v1.3?access_token=s3cret#frag")
    try:
        load_config()
        raise AssertionError("userinfo")
    except ConfigError as exc:
        assert "s3cret" not in str(exc)
    monkeypatch.setenv("ADFLOW_API_BASE", SANDBOX_API + "?access_token=s3cret#frag")
    config = load_config()
    assert config.api_base == SANDBOX_API.rstrip("/")
    assert "s3cret" not in config.api_base
    assert "?" not in config.api_base


def test_emergency_stop_redacts_the_token(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]
    secret = store.read_token()
    assert secret

    def boom(self, advertiser_id):
        raise RuntimeError(f"NETWORK BLOCKED access_token={secret}")

    monkeypatch.setattr(TikTokAPI, "campaign_get", boom)
    page = client.post("/ai", data={"csrf": _csrf(client, "/ai"), "action": "emergency", "enabled": "1"}, follow_redirects=True)
    text = page.get_data(as_text=True)
    assert page.status_code == 200
    assert secret not in text
    assert "access_token=***" in text or "***" in text
    assert store.get_setting("launch_halt") == "1"
    assert secret not in _safe_detail(RuntimeError(f"access_token={secret}"), secret)
