"""40100 và 40016 dừng endpoint 300 giây. Không nằm sau oauth_mode."""

import pytest

import app as app_module
from tiktok_api import APP_THROTTLE_CODES, TikTokAPI, TikTokError, clear_endpoint_pauses


def test_40100_is_not_a_token_error_and_40016_shares_the_app_message():
    assert "40100" not in app_module._TOKEN_CODES
    assert APP_THROTTLE_CODES == {"40100", "40016"}
    app_limit = TikTokError("too many", code=40100, request_id="rid-app")
    assert app_module._error_kind(app_limit) == "app_throttle"
    assert "5 phút" in app_module._friendly_notice(app_limit, "bcs", [])
    assert "rid-app" in app_module._friendly_notice(app_limit, "bcs", [])
    account = TikTokError("advertiser qps", code=40133, request_id="rid-adv")
    assert app_module._error_kind(account) == "account_throttle"
    assert "tài khoản" in app_module._friendly_notice(account, "info", ["TK"])


def test_40100_and_40016_do_not_burst(monkeypatch):
    calls = []

    def once(self, method, path, **kwargs):
        calls.append((path, kwargs.get("body")))
        code = 40016 if "adgroup" in path else 40100
        return {"code": code, "message": "too many", "request_id": "r1", "data": {}}

    monkeypatch.setattr(TikTokAPI, "_once", once)
    clear_endpoint_pauses()
    api = TikTokAPI("http://127.0.0.1:9/open_api/v1.3", "token-value")
    try:
        with pytest.raises(TikTokError):
            api.campaign_create({"advertiser_id": "1", "campaign_name": "x", "objective_type": "TRAFFIC"})
        with pytest.raises(TikTokError) as paused:
            api.campaign_create({"advertiser_id": "1", "campaign_name": "x", "objective_type": "TRAFFIC"})
        assert len(calls) == 1
        assert "5 phút" in str(paused.value)
        with pytest.raises(TikTokError):
            api.adgroup_create({"advertiser_id": "1"})
        with pytest.raises(TikTokError):
            api.adgroup_create({"advertiser_id": "1"})
        assert len(calls) == 2
    finally:
        clear_endpoint_pauses()
