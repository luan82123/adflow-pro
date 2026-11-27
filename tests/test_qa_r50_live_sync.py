"""QA R50: đồng bộ đúng payload v1.3 thật, và redirect OAuth là localhost."""

import json
import os
import urllib.parse
import urllib.request

import app as app_module
import appconfig
from appconfig import load_config
from tests.test_qa_r18 import _csrf
from tiktok_api import TikTokAPI, TikTokError

BC_ID = "7000000000000000001"
ADV_ID = "7000000000000000002"
ORPHAN = "7200000000000002099"

NESTED_BC = {
    "bc_info": {
        "bc_id": BC_ID,
        "name": "Agency BC",
        "status": "ENABLE",
        "type": "AGENCY",
        "currency": "USD",
        "timezone": "America/Los_Angeles",
    },
    "user_role": "ADMIN",
    "ext_user_role": {"finance_role": "FINANCE_MANAGER"},
}

ASSET = {
    "asset_id": ADV_ID,
    "asset_name": "Shop A",
    "asset_type": "ADVERTISER",
    "advertiser_role": "ADMIN",
}

INFO = {
    "advertiser_id": ADV_ID,
    "advertiser_name": "Shop A",
    "status": "STATUS_ENABLE",
    "currency": "USD",
    "balance": 12,
    "owner_bc_id": BC_ID,
}


def _sync(client):
    return client.post("/sync", data={"csrf": _csrf(client)}, follow_redirects=True)


def _ids(count: int, start: int = 8000000000000000000) -> list[str]:
    return [str(start + i) for i in range(count)]


def test_nested_bc_items_are_saved_and_blank_ids_are_skipped(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]

    def bc_get(self, page=1, page_size=50):
        assert page_size <= 50
        assert page == 1
        return {
            "list": [NESTED_BC, {"bc_id": "flat-1", "name": "Flat BC"}, {"user_role": "ADMIN"}],
            "page_info": {"page": 1, "page_size": 50, "total_number": 2, "total_page": 1},
        }

    def bc_asset_get(self, bc_id, asset_type="ADVERTISER", page=1):
        if asset_type == "PIXEL":  # đồng bộ pixel cấp BC (máy khách 958 TKQC chưa chia sẻ pixel)
            return {"list": []}
        assert asset_type == "ADVERTISER"
        if page > 1 or bc_id != BC_ID:
            return {"list": [], "page_info": {"page": page, "total_page": 1}}
        return {"list": [ASSET], "page_info": {"page": 1, "page_size": 50, "total_page": 1}}

    def advertiser_info(self, advertiser_ids):
        assert isinstance(advertiser_ids, list)
        return {"list": [INFO] if ADV_ID in advertiser_ids else []}

    monkeypatch.setattr(TikTokAPI, "bc_get", bc_get)
    monkeypatch.setattr(TikTokAPI, "bc_asset_get", bc_asset_get)
    monkeypatch.setattr(TikTokAPI, "advertiser_info", advertiser_info)
    page = _sync(client)
    assert "Đồng bộ thất bại" not in page.get_data(as_text=True)
    saved = {row["bc_id"]: row["name"] for row in store.list_bcs()}
    assert saved.get(BC_ID) == "Agency BC"
    assert saved.get("flat-1") == "Flat BC"
    assert "" not in saved
    account = next(row for row in store.list_accounts() if row["advertiser_id"] == ADV_ID)
    assert account["bc_id"] == BC_ID
    assert account["name"] == "Shop A"
    assert account["currency"] == "USD"


def test_token_with_21_advertisers_and_no_bcs_saves_21_accounts(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]
    ids = _ids(21)
    store.save_token(store.read_token() or "tok-r50", ids)

    monkeypatch.setattr(TikTokAPI, "bc_get", lambda self, page=1, page_size=50: {"list": [], "page_info": {"total_page": 0}})
    monkeypatch.setattr(TikTokAPI, "advertiser_info", lambda self, advertiser_ids: {"list": [
        {"advertiser_id": item, "advertiser_name": f"TK {item[-2:]}", "status": "STATUS_ENABLE", "currency": "VND", "balance": 1}
        for item in advertiser_ids
    ]})
    page = _sync(client)
    assert "Đồng bộ thất bại" not in page.get_data(as_text=True)
    saved = {row["advertiser_id"]: row for row in store.list_accounts()}
    assert set(saved) == set(ids)
    assert all(row["bc_id"] == "" for row in saved.values())
    assert len(saved) == 21


def test_advertiser_info_is_batched_at_100(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]
    ids = _ids(150)
    store.save_token(store.read_token() or "tok-r50", ids)
    batches: list[int] = []

    def advertiser_info(self, advertiser_ids):
        assert isinstance(advertiser_ids, list)
        assert len(advertiser_ids) <= 100
        batches.append(len(advertiser_ids))
        return {"list": []}

    monkeypatch.setattr(TikTokAPI, "bc_get", lambda self, page=1, page_size=50: {"list": [], "page_info": {"total_page": 0}})
    monkeypatch.setattr(TikTokAPI, "advertiser_info", advertiser_info)
    page = _sync(client)
    assert "Đồng bộ thất bại" not in page.get_data(as_text=True)
    assert sorted(batches) == [50, 100]
    assert len(store.list_accounts()) == 150


def test_bc_and_asset_lists_are_paged(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]
    store.save_token(store.read_token() or "tok-r50", [])
    pages: list[int] = []
    asset_pages: list[tuple[str, int]] = []

    def bc_get(self, page=1, page_size=50):
        assert page_size == 50
        pages.append(page)
        if page == 1:
            rows = [{"bc_info": {"bc_id": f"bc-{i}", "name": f"BC {i}"}, "user_role": "ADMIN"} for i in range(50)]
            return {"list": rows, "page_info": {"page": 1, "page_size": 50, "total_page": 2, "total_number": 51}}
        if page == 2:
            return {"list": [{"bc_info": {"bc_id": "bc-50", "name": "BC 50"}, "user_role": "ADMIN"}], "page_info": {"page": 2, "page_size": 50, "total_page": 2}}
        return {"list": [], "page_info": {"page": page, "total_page": 2}}

    def bc_asset_get(self, bc_id, asset_type="ADVERTISER", page=1):
        asset_pages.append((bc_id, page))
        if bc_id != "bc-0":
            return {"list": [], "page_info": {"page": page, "total_page": 1}}
        if page == 1:
            rows = [{"asset_id": f"adv-{i}", "asset_name": f"Ad {i}", "asset_type": "ADVERTISER"} for i in range(50)]
            return {"list": rows, "page_info": {"page": 1, "page_size": 50, "total_page": 2}}
        if page == 2:
            return {"list": [{"asset_id": "adv-50", "asset_name": "Ad 50", "asset_type": "ADVERTISER"}], "page_info": {"page": 2, "total_page": 2}}
        return {"list": [], "page_info": {"total_page": 2}}

    monkeypatch.setattr(TikTokAPI, "bc_get", bc_get)
    monkeypatch.setattr(TikTokAPI, "bc_asset_get", bc_asset_get)
    monkeypatch.setattr(TikTokAPI, "advertiser_info", lambda self, advertiser_ids: {"list": []})
    page = _sync(client)
    assert "Đồng bộ thất bại" not in page.get_data(as_text=True)
    assert pages == [1, 2]
    assert ("bc-0", 1) in asset_pages and ("bc-0", 2) in asset_pages
    assert len(store.list_bcs()) == 51
    assert len(store.list_accounts()) == 51


def test_one_bc_failure_does_not_drop_the_others(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]

    def bc_get(self, page=1, page_size=50):
        return {
            "list": [
                {"bc_info": {"bc_id": "bc-ok", "name": "Còn lại"}, "user_role": "ADMIN"},
                {"bc_info": {"bc_id": "bc-bad", "name": "Lỗi"}, "user_role": "ADMIN"},
            ],
            "page_info": {"page": 1, "total_page": 1},
        }

    def bc_asset_get(self, bc_id, asset_type="ADVERTISER", page=1):
        if bc_id == "bc-bad":
            raise TikTokError("bc asset down")
        return {"list": [{"asset_id": "adv-ok", "asset_name": "Giữ", "asset_type": "ADVERTISER"}], "page_info": {"total_page": 1}}

    monkeypatch.setattr(TikTokAPI, "bc_get", bc_get)
    monkeypatch.setattr(TikTokAPI, "bc_asset_get", bc_asset_get)
    monkeypatch.setattr(TikTokAPI, "advertiser_info", lambda self, advertiser_ids: {"list": []})
    page = _sync(client)
    text = page.get_data(as_text=True)
    assert "Đồng bộ thất bại" not in text
    names = {row["bc_id"]: row["name"] for row in store.list_bcs()}
    assert names.get("bc-ok") == "Còn lại"
    assert names.get("bc-bad") == "Lỗi"
    assert any(row["advertiser_id"] == "adv-ok" and row["bc_id"] == "bc-ok" for row in store.list_accounts())


def test_failed_detail_batch_keeps_ids_and_warns(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]
    store.save_token(store.read_token() or "tok-r50", ["adv-keep"])

    monkeypatch.setattr(TikTokAPI, "bc_get", lambda self, page=1, page_size=50: {"list": [], "page_info": {"total_page": 0}})

    def advertiser_info(self, advertiser_ids):
        raise TikTokError("info down")

    monkeypatch.setattr(TikTokAPI, "advertiser_info", advertiser_info)
    page = _sync(client)
    assert "Đồng bộ thất bại" not in page.get_data(as_text=True)
    assert any(row["advertiser_id"] == "adv-keep" for row in store.list_accounts())
    detail = " ".join(row.get("detail") or "" for row in store.recent_audit(8))
    assert "Không đọc được chi tiết" in detail


def test_replace_rolls_back_and_the_next_commit_keeps_old_rows(app):
    store = app.extensions["adflow"]["store"]
    store.replace_bcs([{"bc_id": "old-bc", "name": "Cũ"}])
    store.replace_accounts([{"advertiser_id": "old-adv", "bc_id": "old-bc", "name": "TK cũ", "status": "ENABLE", "currency": "VND", "balance": 3}])
    store.replace_members("old-bc", [{"email": "old@example.com", "user_role": "ADMIN", "user_id": "1"}])
    try:
        store.replace_bcs([{"bc_id": "new-bc", "name": "Mới"}, {"name": "thiếu id"}])
        raise AssertionError("replace_bcs phải lỗi")
    except KeyError:
        pass
    store.set_setting("r50-after-bc", "1")
    assert [row["bc_id"] for row in store.list_bcs()] == ["old-bc"]
    try:
        store.replace_accounts([
            {"advertiser_id": "new-adv", "name": "Mới"},
            {"name": "thiếu advertiser"},
        ])
        raise AssertionError("replace_accounts phải lỗi")
    except KeyError:
        pass
    store.set_setting("r50-after-adv", "1")
    assert [row["advertiser_id"] for row in store.list_accounts()] == ["old-adv"]
    try:
        store.replace_members("old-bc", [{"user_email": "new@example.com", "user_id": "2"}, "không phải dict"])
        raise AssertionError("replace_members phải lỗi")
    except (TypeError, KeyError):
        pass
    store.set_setting("r50-after-member", "1")
    emails = [row["email"] for row in store.list_members("old-bc")]
    assert emails == ["old@example.com"]


def test_members_accept_user_email(app):
    store = app.extensions["adflow"]["store"]
    store.replace_members("bc-mail", [{"user_id": "9", "user_name": "Buyer", "user_role": "ADMIN", "user_email": "buyer@example.com"}])
    rows = store.list_members("bc-mail")
    assert rows[0]["email"] == "buyer@example.com"
    assert rows[0]["user_role"] == "ADMIN"


def test_oauth_finish_syncs_the_nested_bc(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]
    started = client.get("/auth", follow_redirects=False)
    state = started.headers["Location"].split("state=")[-1].split("&")[0]

    def exchange(self, app_id, secret, auth_code):
        return {"access_token": "oauth-r50-token", "advertiser_ids": [ADV_ID], "scope": [1]}

    def bc_get(self, page=1, page_size=50):
        return {"list": [NESTED_BC], "page_info": {"page": 1, "total_page": 1}}

    def bc_asset_get(self, bc_id, asset_type="ADVERTISER", page=1):
        return {"list": [ASSET], "page_info": {"total_page": 1}}

    monkeypatch.setattr(TikTokAPI, "exchange_token", exchange)
    monkeypatch.setattr(TikTokAPI, "bc_get", bc_get)
    monkeypatch.setattr(TikTokAPI, "bc_asset_get", bc_asset_get)
    monkeypatch.setattr(TikTokAPI, "advertiser_info", lambda self, advertiser_ids: {"list": [INFO]})
    page = client.get(f"/callback?auth_code=abc&state={state}", follow_redirects=True)
    text = page.get_data(as_text=True)
    assert "Đồng bộ sau OAuth thất bại" not in text
    assert "oauth-r50-token" not in text
    assert any(row["bc_id"] == BC_ID and row["name"] == "Agency BC" for row in store.list_bcs())
    assert any(row["advertiser_id"] == ADV_ID for row in store.list_accounts())


def test_sync_requests_are_gets(app, client, monkeypatch):
    methods: list[str] = []
    original = TikTokAPI._request

    def wrapped(self, method, path, **kwargs):
        if path.startswith(("/bc/", "/advertiser/info", "/pixel/", "/identity/")):
            methods.append(method)
        return original(self, method, path, **kwargs)

    monkeypatch.setattr(TikTokAPI, "_request", wrapped)
    page = _sync(client)
    assert "Đồng bộ thất bại" not in page.get_data(as_text=True)
    assert methods
    assert set(methods) == {"GET"}


def test_mock_returns_live_shapes_and_only_the_requested_advertisers(mock_port):
    base = f"http://127.0.0.1:{mock_port}/open_api/v1.3"
    body = json.dumps({"app_id": "mock-app", "secret": "mock-secret", "auth_code": "r50"}).encode()
    token_payload = json.loads(urllib.request.urlopen(urllib.request.Request(
        base + "/oauth2/access_token/",
        data=body,
        headers={"Content-Type": "application/json"},
    )).read())
    token = token_payload["data"]["access_token"]
    assert ORPHAN in token_payload["data"]["advertiser_ids"]

    def get(path: str) -> dict:
        request = urllib.request.Request(base + path, headers={"Access-Token": token})
        return json.loads(urllib.request.urlopen(request).read())

    bcs = get("/bc/get/?page=1&page_size=50")
    first = bcs["data"]["list"][0]
    assert first["bc_info"]["bc_id"]
    assert first["bc_info"]["name"]
    assert "page_info" in bcs["data"]
    assert get("/bc/get/?page=1&page_size=51")["code"] == 40002
    missing = get("/bc/asset/get/")
    assert missing["code"] == 40002
    assets = get("/bc/asset/get/?bc_id=7100000000000001001&asset_type=ADVERTISER&page=1&page_size=50")
    asset = assets["data"]["list"][0]
    assert asset["asset_id"]
    assert asset["asset_name"]
    assert "advertiser_id" not in asset
    assert "page_info" in assets["data"]
    one = get("/advertiser/info/?advertiser_ids=" + urllib.parse.quote('["7200000000000002001"]'))
    assert [row["advertiser_id"] for row in one["data"]["list"]] == ["7200000000000002001"]
    none = get("/advertiser/info/?advertiser_ids=" + urllib.parse.quote('["no-such-advertiser"]'))
    assert none["data"]["list"] == []
    members = get("/bc/member/get/?bc_id=7100000000000001001")
    assert members["data"]["list"][0]["user_email"]
    assert get("/bc/member/get/")["code"] == 40002


def test_seed_keeps_the_advertiser_that_belongs_to_no_bc(app):
    store = app.extensions["adflow"]["store"]
    row = next(item for item in store.list_accounts() if item["advertiser_id"] == ORPHAN)
    assert row["bc_id"] == ""
    assert row["name"]


def test_public_base_defaults_to_localhost_and_port_does_not_override_it(monkeypatch, tmp_path):
    monkeypatch.delenv("ADFLOW_PUBLIC_BASE", raising=False)
    monkeypatch.delenv("ADFLOW_API_BASE", raising=False)
    monkeypatch.delenv("ADFLOW_AUTH_BASE", raising=False)
    monkeypatch.setenv("ADFLOW_MODE", "live")
    monkeypatch.setenv("ADFLOW_DATA", str(tmp_path))
    monkeypatch.setenv("ADFLOW_DB", str(tmp_path / "adflow.db"))
    monkeypatch.setenv("ADFLOW_PORT", "8765")
    appconfig._dotenv_cache = None
    config = load_config()
    assert config.public_base == "http://localhost:8765"
    assert config.redirect_uri == "http://localhost:8765/callback"

    monkeypatch.setenv("ADFLOW_PUBLIC_BASE", "http://localhost:9999")
    appconfig._dotenv_cache = None
    monkeypatch.setattr(app_module, "_start_scheduler", lambda app: None)
    monkeypatch.setattr("flask.Flask.run", lambda *args, **kwargs: None)
    appconfig.bind_runtime_config(None)
    try:
        app_module.main(["--port", "18765"])
    finally:
        appconfig.bind_runtime_config(None)
        appconfig._dotenv_cache = None
    assert os.environ["ADFLOW_PUBLIC_BASE"] == "http://localhost:9999"
    assert load_config().public_base == "http://localhost:9999"
    assert load_config().port == 18765


def test_loopback_get_redirects_to_localhost_but_post_and_callback_stay(app, client):
    page = client.get("/settings?tab=1", headers={"Host": "127.0.0.1:8765"})
    assert page.status_code == 302
    assert page.headers["Location"] == "http://localhost:8765/settings?tab=1"
    posted = client.post("/sync", data={"csrf": _csrf(client)}, headers={"Host": "127.0.0.1:8765"}, follow_redirects=False)
    assert not str(posted.headers.get("Location") or "").startswith("http://localhost")
    callback = client.get("/callback?auth_code=x&state=y", headers={"Host": "127.0.0.1:8765"}, follow_redirects=False)
    assert not str(callback.headers.get("Location") or "").startswith("http://localhost")
    stayed = client.get("/settings", headers={"Host": "localhost:8765"})
    assert stayed.status_code == 200
    health = client.get("/healthz", headers={"Host": "127.0.0.1:8765"})
    assert health.status_code == 200


def test_explicit_ipv4_public_base_is_not_sent_to_localhost(app, client):
    config = app.extensions["adflow"]["config"]
    config.public_base = "http://127.0.0.1:8765"
    stayed = client.get("/settings", headers={"Host": "127.0.0.1:8765"})
    assert stayed.status_code == 200
    moved = client.get("/settings?tab=1", headers={"Host": "localhost:8765"})
    assert moved.status_code == 302
    assert moved.headers["Location"] == "http://127.0.0.1:8765/settings?tab=1"


def test_ipv6_loopback_redirects_to_the_public_base(app, client):
    page = client.get("/settings?tab=1", headers={"Host": "[::1]:8765"})
    assert page.status_code == 302
    assert page.headers["Location"] == "http://localhost:8765/settings?tab=1"


def test_foreign_host_is_never_redirected(app, client):
    page = client.get("/settings", headers={"Host": "evil.example"})
    assert page.status_code == 200
    assert "Location" not in page.headers


def test_redirect_uses_the_public_base_port(app, client):
    config = app.extensions["adflow"]["config"]
    config.public_base = "http://localhost:9999"
    page = client.get("/accounts", headers={"Host": "127.0.0.1:1111"})
    assert page.status_code == 302
    assert page.headers["Location"] == "http://localhost:9999/accounts"


def _counts(store) -> tuple[int, int, int, int]:
    return (
        len(store.list_bcs()),
        len(store.list_accounts()),
        len(store.list_pixels()),
        len(store.list_identities()),
    )


def test_total_outage_keeps_every_table_and_reports_failure(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]
    before = _counts(store)
    assert before[2] and before[3]

    def down(self, *args, **kwargs):
        raise TikTokError("Không kết nối được TikTok API")

    monkeypatch.setattr(TikTokAPI, "bc_get", down)
    monkeypatch.setattr(TikTokAPI, "advertiser_info", down)
    page = _sync(client)
    text = page.get_data(as_text=True)
    assert "Đồng bộ thất bại" in text
    assert "Đã đồng bộ" not in text
    assert _counts(store) == before


def test_one_account_pixel_failure_keeps_its_pixels(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]
    accounts = store.list_accounts()
    kept = accounts[0]["advertiser_id"]
    other = accounts[1]["advertiser_id"]
    store.replace_pixels([
        {"pixel_id": "px-kept", "pixel_name": "Pixel giữ", "advertiser_id": kept, "pixel_code": "KEEP", "bc_id": accounts[0]["bc_id"]},
        {"pixel_id": "px-old", "pixel_name": "Pixel cũ", "advertiser_id": other, "pixel_code": "OLD", "bc_id": accounts[1]["bc_id"]},
    ])

    def pixel_list(self, advertiser_id):
        if str(advertiser_id) == str(kept):
            raise TikTokError("pixel down")
        return {"pixels": [{"pixel_id": f"px-new-{advertiser_id}", "pixel_name": "Pixel mới", "pixel_code": "NEW"}]}

    monkeypatch.setattr(TikTokAPI, "pixel_list", pixel_list)
    page = _sync(client)
    text = page.get_data(as_text=True)
    assert "Đồng bộ thất bại" not in text
    assert "Không đọc được pixel hoặc danh tính" in text
    saved = {row["pixel_id"]: row for row in store.list_pixels()}
    assert "px-kept" in saved
    assert saved["px-kept"]["advertiser_id"] == kept
    assert f"px-new-{other}" in saved
    assert "px-old" not in saved


def test_one_account_identity_failure_keeps_its_identities(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]
    accounts = store.list_accounts()
    kept = accounts[0]["advertiser_id"]
    other = accounts[1]["advertiser_id"]
    store.replace_identities([
        {"identity_id": "id-kept", "advertiser_id": kept, "identity_type": "CUSTOMIZED_USER", "display_name": "Giữ"},
        {"identity_id": "id-old", "advertiser_id": other, "identity_type": "CUSTOMIZED_USER", "display_name": "Cũ"},
    ])

    def identity_get(self, advertiser_id):
        if str(advertiser_id) == str(kept):
            raise TikTokError("identity down")
        return {"identity_list": [{"identity_id": f"id-new-{advertiser_id}", "identity_type": "CUSTOMIZED_USER", "display_name": "Mới"}]}

    monkeypatch.setattr(TikTokAPI, "identity_get", identity_get)
    page = _sync(client)
    assert "Đồng bộ thất bại" not in page.get_data(as_text=True)
    saved = {row["identity_id"]: row for row in store.list_identities()}
    assert saved["id-kept"]["advertiser_id"] == kept
    assert f"id-new-{other}" in saved
    assert "id-old" not in saved


def test_bc_get_failure_keeps_accounts_that_are_not_on_the_token(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]
    before_bcs = len(store.list_bcs())
    known = [row["advertiser_id"] for row in store.list_accounts()]
    assert len(known) >= 9
    token_ids = known[:3]
    bc_only = known[3:]
    extra = "8000000000000000999"
    store.save_token(store.read_token() or "tok-r50", token_ids + [extra])

    def bc_get(self, page=1, page_size=50):
        raise TikTokError("bc down")

    monkeypatch.setattr(TikTokAPI, "bc_get", bc_get)
    monkeypatch.setattr(
        TikTokAPI,
        "advertiser_info",
        lambda self, advertiser_ids: {"list": [
            {"advertiser_id": item, "advertiser_name": f"TK {item[-2:]}", "status": "STATUS_ENABLE", "currency": "VND", "balance": 1}
            for item in advertiser_ids
        ]},
    )
    page = _sync(client)
    assert "Đồng bộ thất bại" not in page.get_data(as_text=True)
    assert len(store.list_bcs()) == before_bcs
    saved = {row["advertiser_id"] for row in store.list_accounts()}
    assert set(bc_only) <= saved
    assert set(token_ids) <= saved
    assert extra in saved


def test_portless_public_base_redirects_without_a_default_port(app, client):
    config = app.extensions["adflow"]["config"]
    config.public_base = "http://localhost"
    page = client.get("/settings?tab=1", headers={"Host": "127.0.0.1:8765"})
    assert page.status_code == 302
    assert page.headers["Location"] == "http://localhost/settings?tab=1"


def test_bc_get_failure_keeps_bcs_and_loads_the_token_accounts(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]
    before = len(store.list_bcs())
    assert before
    ids = _ids(21)
    bc_id = store.list_bcs()[0]["bc_id"]
    store.replace_accounts([
        {"advertiser_id": ids[0], "bc_id": bc_id, "name": "Giữ BC", "status": "ENABLE", "currency": "VND", "balance": 1},
    ])
    store.save_token(store.read_token() or "tok-r50", ids)

    def bc_get(self, page=1, page_size=50):
        raise TikTokError("bc down")

    monkeypatch.setattr(TikTokAPI, "bc_get", bc_get)
    monkeypatch.setattr(TikTokAPI, "advertiser_info", lambda self, advertiser_ids: {"list": [
        {"advertiser_id": item, "advertiser_name": "TK", "status": "STATUS_ENABLE", "currency": "VND", "balance": 1}
        for item in advertiser_ids
    ]})
    page = _sync(client)
    text = page.get_data(as_text=True)
    assert "Đã đồng bộ" in text
    assert "Đồng bộ thất bại" not in text
    assert "Không đọc được" in text
    assert len(store.list_bcs()) == before
    saved = {row["advertiser_id"]: row for row in store.list_accounts()}
    assert set(saved) == set(ids)
    assert saved[ids[0]]["bc_id"] == bc_id


def test_oauth_finish_flashes_a_sync_warning(app, client, monkeypatch):
    started = client.get("/auth", follow_redirects=False)
    state = started.headers["Location"].split("state=")[-1].split("&")[0]

    def exchange(self, app_id, secret, auth_code):
        return {"access_token": "oauth-r50-warn", "advertiser_ids": [ADV_ID], "scope": []}

    def bc_get(self, page=1, page_size=50):
        raise TikTokError("bc down")

    monkeypatch.setattr(TikTokAPI, "exchange_token", exchange)
    monkeypatch.setattr(TikTokAPI, "bc_get", bc_get)
    monkeypatch.setattr(TikTokAPI, "advertiser_info", lambda self, advertiser_ids: {"list": [INFO]})
    page = client.get(f"/callback?auth_code=abc&state={state}", follow_redirects=True)
    text = page.get_data(as_text=True)
    assert "Đã kết nối TikTok" in text
    assert "Đồng bộ sau OAuth thất bại" not in text
    assert "Không đọc được" in text
    assert "oauth-r50-warn" not in text


def test_pending_delete_is_rolled_back_before_replace(app):
    store = app.extensions["adflow"]["store"]
    store.replace_bcs([{"bc_id": "old-bc", "name": "Cũ"}])
    store.replace_pixels([{"pixel_id": "p-old", "pixel_name": "Pixel cũ", "advertiser_id": "a", "pixel_code": "POLD"}])
    store.replace_identities([{"identity_id": "id-old", "advertiser_id": "a", "identity_type": "CUSTOMIZED_USER", "display_name": "Cũ"}])
    store._conn.execute("DELETE FROM business_centers")
    store._conn.execute("DELETE FROM pixels")
    store._conn.execute("DELETE FROM identities")
    assert store._conn.in_transaction
    try:
        store.replace_bcs([{"name": "thiếu id"}])
        raise AssertionError("replace_bcs phải lỗi")
    except KeyError:
        pass
    try:
        store.replace_pixels([{"pixel_id": "p-new", "pixel_name": "Mới", "events": {1, 2}}])
        raise AssertionError("replace_pixels phải lỗi")
    except TypeError:
        pass
    try:
        store.replace_identities([{"display_name": "thiếu id"}])
        raise AssertionError("replace_identities phải lỗi")
    except KeyError:
        pass
    store.set_setting("r50-after-pending", "1")
    assert [row["bc_id"] for row in store.list_bcs()] == ["old-bc"]
    assert [row["pixel_id"] for row in store.list_pixels()] == ["p-old"]
    assert [row["identity_id"] for row in store.list_identities()] == ["id-old"]


def test_settings_and_auth_error_show_the_localhost_redirect(app, client):
    config = app.extensions["adflow"]["config"]
    settings = client.get("/settings").get_data(as_text=True)
    assert config.redirect_uri in settings
    assert 'id="copy-redirect"' in settings
    assert "localhost" in config.redirect_uri
    error = client.get("/auth_error").get_data(as_text=True)
    assert config.redirect_uri in error
