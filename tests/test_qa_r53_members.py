"""QA R53: lỗi thành viên BC phải hiện mã TikTok, không lộ token."""

import logging

from tests.test_qa_r18 import _csrf
from tiktok_api import TikTokAPI, TikTokError

A1 = "7200000000000002001"
A2 = "7200000000000002002"


def _sync(client):
    return client.post("/sync", data={"csrf": _csrf(client)}, follow_redirects=True)


def _quiet_catalog(monkeypatch):
    monkeypatch.setattr(
        TikTokAPI,
        "bc_get",
        lambda self, page=1, page_size=50: {"list": [{"bc_id": "bc-1", "name": "Một"}], "page_info": {"total_page": 1}},
    )
    monkeypatch.setattr(
        TikTokAPI,
        "bc_asset_get",
        lambda self, bc_id, asset_type="ADVERTISER", page=1: {
            "list": [{"asset_id": A1, "asset_name": "TK 1", "asset_type": "ADVERTISER"}],
            "page_info": {"total_page": 1},
        },
    )
    monkeypatch.setattr(
        TikTokAPI,
        "advertiser_info",
        lambda self, advertiser_ids: {"list": [{"advertiser_id": A1, "advertiser_name": "TK 1"}]},
    )
    monkeypatch.setattr(TikTokAPI, "pixel_list", lambda self, advertiser_id: {"pixels": []})
    monkeypatch.setattr(TikTokAPI, "identity_get", lambda self, advertiser_id: {"identity_list": []})


def test_member_permission_error_is_flashed_and_logged_without_the_token(app, client, monkeypatch, caplog):
    store = app.extensions["adflow"]["store"]
    store.replace_members("bc-1", [{"user_email": "keep@example.com", "user_role": "ADMIN", "user_id": "1"}])
    _quiet_catalog(monkeypatch)
    secret = "live-member-token"
    leaked = "https://business-api.tiktok.com/open_api/v1.3/bc/member/get/?bc_id=bc-1&access_token=" + secret

    def bc_member_get(self, bc_id, page=1, page_size=20):
        raise TikTokError(
            "No permission to get members " + leaked + " Access-Token: " + secret,
            code=40001,
            request_id="req-member-55",
        )

    monkeypatch.setattr(TikTokAPI, "bc_member_get", bc_member_get)
    with caplog.at_level(logging.WARNING, logger="adflow"):
        page = _sync(client)
    text = page.get_data(as_text=True)
    audit = " ".join(row.get("detail") or "" for row in store.recent_audit(8))
    assert "Đồng bộ thất bại" not in text
    assert "Không đọc được thành viên" in text
    assert "40001" in text
    assert "Mã hỗ trợ" in text
    assert "request_id=req-member-55" in text
    assert "quyền xem thành viên" in text
    assert "bc-1" in text
    assert any(row["email"] == "keep@example.com" for row in store.list_members("bc-1"))
    for blob in (text, caplog.text, audit):
        assert secret not in blob
        assert "access_token" not in blob.lower()
        assert "business-api.tiktok.com" not in blob
        assert "bc/member/get" not in blob


def test_replace_failure_is_logged_without_the_token(app, client, monkeypatch, caplog):
    store = app.extensions["adflow"]["store"]
    _quiet_catalog(monkeypatch)
    monkeypatch.setattr(TikTokAPI, "bc_member_get", lambda self, bc_id, page=1, page_size=20: {"list": []})

    leaked = "access" + "_token=" + "sekrit"

    def boom(rows):
        raise RuntimeError("disk " + leaked)

    monkeypatch.setattr(store, "replace_identities", boom)
    with caplog.at_level(logging.ERROR, logger="adflow"):
        page = _sync(client)
    text = page.get_data(as_text=True)
    assert "Đồng bộ thất bại" not in text
    assert "Không ghi được danh tính" in text
    assert "access_token=" not in text
    assert "sekrit" not in text
    assert "Không ghi được danh tính" in caplog.text
    assert "access_token=" not in caplog.text
    assert "sekrit" not in caplog.text


def _leak_text(token: str) -> str:
    return " ".join(
        [
            "No permission",
            token,
            "access_token%3D" + token,
            "access_token%3d" + token,
            "ACCESS_TOKEN=" + token,
            "Access-Token: " + token,
            "app-secret-value-99",
        ]
    )


def _assert_clean(blob: str, token: str) -> None:
    assert token not in blob
    assert "app-secret-value-99" not in blob
    assert "access_token" not in blob.lower()


def test_bare_token_encoded_key_and_header_never_reach_flash_log_or_audit(app, client, monkeypatch, caplog):
    store = app.extensions["adflow"]["store"]
    token = store.read_token()
    assert token and len(token) >= 8
    store.set_secret_setting("app_secret", "app-secret-value-99")
    store.replace_members("bc-1", [{"user_email": "keep@example.com", "user_role": "ADMIN", "user_id": "1"}])
    _quiet_catalog(monkeypatch)

    def bc_member_get(self, bc_id, page=1, page_size=20):
        raise TikTokError(_leak_text(token), code=40001, request_id="req-bare-1")

    monkeypatch.setattr(TikTokAPI, "bc_member_get", bc_member_get)
    with caplog.at_level(logging.WARNING, logger="adflow"):
        page = _sync(client)
    text = page.get_data(as_text=True)
    audit = " ".join(row.get("detail") or "" for row in store.recent_audit(8))
    assert "Không đọc được thành viên" in text
    assert "40001" in text
    assert "request_id=req-bare-1" in text
    assert any(row["email"] == "keep@example.com" for row in store.list_members("bc-1"))
    for blob in (text, caplog.text, audit):
        _assert_clean(blob, token)


def test_direct_flash_log_and_audit_all_use_the_same_redact(app, caplog):
    """Ghi thẳng flash, logger và audit, không gọi redact ở chỗ gọi."""
    from flask import get_flashed_messages

    from app import flash

    store = app.extensions["adflow"]["store"]
    token = store.read_token()
    store.set_secret_setting("app_secret", "app-secret-value-99")
    raw = _leak_text(token)
    with caplog.at_level(logging.ERROR, logger="adflow"):
        logging.getLogger("adflow").error(raw)
    store.audit("sync", raw)
    with app.test_request_context():
        flash(raw)
        shown = " ".join(get_flashed_messages())
    audit = " ".join(row.get("detail") or "" for row in store.recent_audit(8))
    for blob in (shown, caplog.text, audit):
        _assert_clean(blob, token)
        assert "***" in blob


def test_question_mark_in_a_message_is_kept_but_url_queries_are_not():
    from app import _redact_secrets

    assert "Giữ phần sau" in _redact_secrets("Lỗi?Giữ phần sau")
    hidden = _redact_secrets("xem https://example.com/path?access_token=abc-secret")
    assert "example.com" not in hidden
    assert "access_token" not in hidden.lower()
    assert "abc-secret" not in hidden


def test_advertiser_info_warning_includes_the_tiktok_error(app, client, monkeypatch):
    _quiet_catalog(monkeypatch)

    def advertiser_info(self, advertiser_ids):
        raise TikTokError("info down", code=40002, request_id="req-info-9")

    monkeypatch.setattr(TikTokAPI, "advertiser_info", advertiser_info)
    monkeypatch.setattr(TikTokAPI, "bc_member_get", lambda self, bc_id, page=1, page_size=20: {"list": []})
    text = _sync(client).get_data(as_text=True)
    assert "Không đọc được chi tiết" in text
    assert "40002" in text
    assert "info down" in text
    assert "request_id=req-info-9" in text


def test_several_catalog_failures_are_all_mentioned(app, client, monkeypatch):
    _quiet_catalog(monkeypatch)
    monkeypatch.setattr("app._token_advertiser_ids", lambda store, mode=None: [A1, A2])
    monkeypatch.setattr(TikTokAPI, "bc_member_get", lambda self, bc_id, page=1, page_size=20: {"list": []})

    def pixel_list(self, advertiser_id):
        raise TikTokError(f"pixel {advertiser_id}", code=40002, request_id=f"px-{advertiser_id[-1]}")

    monkeypatch.setattr(TikTokAPI, "pixel_list", pixel_list)
    text = _sync(client).get_data(as_text=True)
    assert "request_id=px-1" in text
    assert "request_id=px-2" in text
    assert "2 tài khoản" in text


def test_bc_member_get_is_a_get_with_page_size_at_most_20():
    seen = {}

    def _request(self, method, path, **kwargs):
        seen["method"] = method
        seen["path"] = path
        seen["params"] = kwargs.get("params") or {}
        return {"list": [], "page_info": {"page": 1, "page_size": 20, "total_page": 1, "total_number": 0}}

    original = TikTokAPI._request
    TikTokAPI._request = _request
    try:
        TikTokAPI("http://127.0.0.1/open_api/v1.3", "tok").bc_member_get("bc-1")
    finally:
        TikTokAPI._request = original
    assert seen["method"] == "GET"
    assert seen["path"] == "/bc/member/get/"
    assert seen["params"]["bc_id"] == "bc-1"
    assert seen["params"]["page"] == 1
    assert seen["params"]["page_size"] <= 20
    assert "user_role" not in seen["params"]


def test_shared_shop_identity_is_listed_once(app):
    from app import _shop_identity_options

    rows = [
        {"identity_id": "shop-1", "identity_type": "TT_USER", "display_name": "Shop chung", "advertiser_id": str(i)}
        for i in range(21)
    ]
    options = _shop_identity_options(rows)
    assert len(options) == 1
    assert options[0]["id"] == "shop-1"
    assert "Shop chung" in options[0]["name"]
