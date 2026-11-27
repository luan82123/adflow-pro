"""QA R51: chỉ thay bảng khi payload đúng dạng. Lỗi hoặc sai kiểu thì giữ dữ liệu cũ."""

import pytest

from appconfig import assert_safe_redirect
from tests.test_qa_r18 import _csrf
from tiktok_api import TikTokAPI, TikTokError


def _sync(client):
    return client.post("/sync", data={"csrf": _csrf(client)}, follow_redirects=True)


@pytest.mark.parametrize("payload", [{"list": "not-a-list"}, {"list": {"bc_id": "x"}}, {"list": None}, None, "not-a-list"])
def test_a_bad_bc_list_does_not_wipe_business_centers(app, client, monkeypatch, payload):
    store = app.extensions["adflow"]["store"]
    before = [row["bc_id"] for row in store.list_bcs()]
    assert before

    monkeypatch.setattr(TikTokAPI, "bc_get", lambda self, page=1, page_size=50: payload)
    page = _sync(client)
    text = page.get_data(as_text=True)
    assert "Đồng bộ thất bại" not in text
    assert "Không đọc được" in text
    assert [row["bc_id"] for row in store.list_bcs()] == before


def test_a_bad_asset_list_keeps_that_bc_accounts(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]
    bc_id = store.list_bcs()[0]["bc_id"]
    owned = {row["advertiser_id"] for row in store.list_accounts() if row["bc_id"] == bc_id}
    assert owned

    def bc_asset_get(self, bc, asset_type="ADVERTISER", page=1):
        if str(bc) == str(bc_id):
            return {"list": "not-a-list"}
        rows = [
            {"asset_id": row["advertiser_id"], "asset_name": row["name"], "asset_type": "ADVERTISER"}
            for row in store.list_accounts()
            if row["bc_id"] == str(bc)
        ]
        return {"list": rows, "page_info": {"total_page": 1}}

    monkeypatch.setattr(TikTokAPI, "bc_asset_get", bc_asset_get)
    page = _sync(client)
    assert "Đồng bộ thất bại" not in page.get_data(as_text=True)
    assert "Không đọc được" in page.get_data(as_text=True)
    saved = {row["advertiser_id"] for row in store.list_accounts()}
    assert owned <= saved


@pytest.mark.parametrize("bad", ["not-a-list", {"advertiser_id": "1"}, None])
def test_a_bad_advertiser_info_list_keeps_names(app, client, monkeypatch, bad):
    store = app.extensions["adflow"]["store"]
    before = {row["advertiser_id"]: row["name"] for row in store.list_accounts()}
    assert before

    monkeypatch.setattr(TikTokAPI, "advertiser_info", lambda self, advertiser_ids: {"list": bad})
    page = _sync(client)
    text = page.get_data(as_text=True)
    assert "Đồng bộ thất bại" not in text
    assert "Không đọc được chi tiết" in text
    after = {row["advertiser_id"]: row["name"] for row in store.list_accounts()}
    assert after == before


def test_a_bad_pixel_or_identity_payload_keeps_the_old_rows(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]
    account = store.list_accounts()[0]
    other = store.list_accounts()[1]["advertiser_id"]
    kept = account["advertiser_id"]
    store.replace_pixels([
        {"pixel_id": "px-kept", "pixel_name": "Giữ", "advertiser_id": kept, "pixel_code": "KEEP", "bc_id": account["bc_id"]},
    ])
    store.replace_identities([
        {"identity_id": "id-kept", "advertiser_id": kept, "identity_type": "CUSTOMIZED_USER", "display_name": "Giữ"},
    ])

    def pixel_list(self, advertiser_id):
        if str(advertiser_id) == str(kept):
            return {"pixels": "not-a-list"}
        return {"pixels": [{"pixel_id": f"px-new-{advertiser_id}", "pixel_name": "Mới", "pixel_code": "NEW"}]}

    def identity_get(self, advertiser_id):
        if str(advertiser_id) == str(kept):
            return {"identity_list": {"identity_id": "nope"}}
        return {"identity_list": [{"identity_id": f"id-new-{advertiser_id}", "display_name": "Mới", "identity_type": "CUSTOMIZED_USER"}]}

    monkeypatch.setattr(TikTokAPI, "pixel_list", pixel_list)
    monkeypatch.setattr(TikTokAPI, "identity_get", identity_get)
    page = _sync(client)
    assert "Không đọc được pixel hoặc danh tính" in page.get_data(as_text=True)
    assert any(row["pixel_id"] == "px-kept" for row in store.list_pixels())
    assert any(row["pixel_id"] == f"px-new-{other}" for row in store.list_pixels())
    assert any(row["identity_id"] == "id-kept" for row in store.list_identities())
    assert any(row["identity_id"] == f"id-new-{other}" for row in store.list_identities())


def test_paging_continues_after_a_full_page_even_if_total_page_says_stop(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]
    store.save_token(store.read_token() or "tok-r51", [])
    pages: list[int] = []

    def bc_get(self, page=1, page_size=50):
        assert page_size == 50
        pages.append(page)
        if page <= 2:
            rows = [{"bc_id": f"p{page}-{i}", "name": f"BC {page}-{i}"} for i in range(50)]
            return {"list": rows, "page_info": {"page": page, "page_size": 50, "total_page": 1}}
        return {"list": [], "page_info": {"total_page": 1}}

    monkeypatch.setattr(TikTokAPI, "bc_get", bc_get)
    monkeypatch.setattr(TikTokAPI, "bc_asset_get", lambda self, bc_id, asset_type="ADVERTISER", page=1: {"list": [], "page_info": {"total_page": 1}})
    monkeypatch.setattr(TikTokAPI, "advertiser_info", lambda self, advertiser_ids: {"list": []})
    page = _sync(client)
    assert "Đồng bộ thất bại" not in page.get_data(as_text=True)
    assert pages[:3] == [1, 2, 3]
    assert len(store.list_bcs()) == 100


def test_loopback_redirect_drops_code_and_state_regardless_of_case(app, client):
    config = app.extensions["adflow"]["config"]
    config.public_base = "http://localhost:8765"
    page = client.get("/settings?tab=1&CODE=secret-code&State=secret-state", headers={"Host": "127.0.0.1:8765"})
    assert page.status_code == 302
    location = page.headers["Location"]
    assert "tab=1" in location
    assert "code=" not in location.lower()
    assert "state=" not in location.lower()


def test_sync_and_oauth_flashes_do_not_name_the_access_token(app, client, monkeypatch):
    def bc_get(self, page=1, page_size=50):
        raise TikTokError("boom access_token=super-secret Access-Token: super-secret")

    monkeypatch.setattr(TikTokAPI, "bc_get", bc_get)
    synced = _sync(client)
    assert "access_token=" not in synced.get_data(as_text=True)
    assert "Access-Token" not in synced.get_data(as_text=True)

    started = client.get("/auth", follow_redirects=False)
    state = started.headers["Location"].split("state=")[-1].split("&")[0]

    def exchange(self, app_id, secret, auth_code):
        return {"access_token": "oauth-secret-token", "advertiser_ids": ["1"], "scope": []}

    def info(self, advertiser_ids):
        raise TikTokError("access_token=oauth-secret-token")

    monkeypatch.setattr(TikTokAPI, "exchange_token", exchange)
    monkeypatch.setattr(TikTokAPI, "advertiser_info", info)
    page = client.get(f"/callback?auth_code=abc&state={state}", follow_redirects=True)
    text = page.get_data(as_text=True)
    assert "access_token=" not in text
    assert "oauth-secret-token" not in text


def test_loopback_redirect_drops_oauth_query_params(app, client):
    config = app.extensions["adflow"]["config"]
    config.public_base = "http://localhost:8765"
    page = client.get("/settings?tab=1&code=secret-code&state=secret-state", headers={"Host": "127.0.0.1:8765"})
    assert page.status_code == 302
    location = page.headers["Location"]
    assert location.startswith("http://localhost:8765/settings?")
    assert "tab=1" in location
    assert "code=" not in location
    assert "state=" not in location


@pytest.mark.parametrize(
    "payload",
    [{}, None, {"list": "not-a-list"}, {"list": {"user_email": "bad@example.com"}}, "error", {"list": []}],
)
def test_member_payload_keeps_old_rows_unless_the_list_is_really_empty(app, client, monkeypatch, payload):
    store = app.extensions["adflow"]["store"]
    bc_id = store.list_bcs()[0]["bc_id"]
    store.replace_members(bc_id, [{"user_email": "keep@example.com", "user_role": "ADMIN", "user_id": "1"}])

    def bc_member_get(self, bc, page=1, page_size=20):
        if payload == "error":
            raise TikTokError("member down")
        return payload

    monkeypatch.setattr(TikTokAPI, "bc_member_get", bc_member_get)
    page = _sync(client)
    text = page.get_data(as_text=True)
    emails = [row["email"] for row in store.list_members(bc_id)]
    assert "Đồng bộ thất bại" not in text
    if payload == {"list": []}:
        assert emails == []
    else:
        assert "keep@example.com" in emails
        assert "Không đọc được thành viên" in text


@pytest.mark.parametrize("kind", ["bc", "asset", "info", "pixel", "identity"])
def test_a_non_dict_list_item_is_a_read_failure(app, client, monkeypatch, kind):
    store = app.extensions["adflow"]["store"]
    bc_ids = [row["bc_id"] for row in store.list_bcs()]
    names = {row["advertiser_id"]: row["name"] for row in store.list_accounts()}
    account = store.list_accounts()[0]
    kept = account["advertiser_id"]
    store.replace_pixels([
        {"pixel_id": "px-kept", "pixel_name": "Giữ", "advertiser_id": kept, "pixel_code": "KEEP", "bc_id": account["bc_id"]},
    ])
    store.replace_identities([
        {"identity_id": "id-kept", "advertiser_id": kept, "identity_type": "CUSTOMIZED_USER", "display_name": "Giữ"},
    ])
    bad = ["x"]

    def bc_get(self, page=1, page_size=50):
        return {"list": bad}

    def bc_asset_get(self, bc, asset_type="ADVERTISER", page=1):
        return {"list": bad}

    def advertiser_info(self, advertiser_ids):
        return {"list": bad}

    def pixel_list(self, advertiser_id):
        return {"pixels": bad}

    def identity_get(self, advertiser_id):
        return {"identity_list": bad}

    if kind == "bc":
        monkeypatch.setattr(TikTokAPI, "bc_get", bc_get)
    elif kind == "asset":
        monkeypatch.setattr(TikTokAPI, "bc_asset_get", bc_asset_get)
    elif kind == "info":
        monkeypatch.setattr(TikTokAPI, "advertiser_info", advertiser_info)
    elif kind == "pixel":
        monkeypatch.setattr(TikTokAPI, "pixel_list", pixel_list)
    else:
        monkeypatch.setattr(TikTokAPI, "identity_get", identity_get)
    page = _sync(client)
    text = page.get_data(as_text=True)
    assert "Đồng bộ thất bại" not in text
    assert "Không đọc được" in text
    if kind == "bc":
        assert [row["bc_id"] for row in store.list_bcs()] == bc_ids
    elif kind in ("asset", "info"):
        assert {row["advertiser_id"]: row["name"] for row in store.list_accounts()} == names
    elif kind == "pixel":
        assert any(row["pixel_id"] == "px-kept" for row in store.list_pixels())
    else:
        assert any(row["identity_id"] == "id-kept" for row in store.list_identities())


def test_repeated_page_stops_when_no_new_ids_arrive(app, client, monkeypatch):
    calls: list[int] = []

    def bc_get(self, page=1, page_size=50):
        calls.append(page)
        rows = [{"bc_id": f"same-{i}", "name": "Same"} for i in range(50)]
        return {"list": rows, "page_info": {"page": page, "page_size": 50, "total_page": 99}}

    monkeypatch.setattr(TikTokAPI, "bc_get", bc_get)
    monkeypatch.setattr(TikTokAPI, "bc_asset_get", lambda self, bc_id, asset_type="ADVERTISER", page=1: {"list": [], "page_info": {"total_page": 1}})
    monkeypatch.setattr(TikTokAPI, "advertiser_info", lambda self, advertiser_ids: {"list": []})
    page = _sync(client)
    assert "Đồng bộ thất bại" not in page.get_data(as_text=True)
    assert calls == [1, 2]


def test_redirect_uri_stays_on_loopback_unless_explicitly_allowed(monkeypatch):
    monkeypatch.delenv("ADFLOW_ALLOW_PUBLIC_REDIRECT", raising=False)
    assert_safe_redirect("http://localhost:8765/callback")
    assert_safe_redirect("http://127.0.0.1:8765/callback")
    assert_safe_redirect("http://[::1]:8765/callback")
    with pytest.raises(ValueError):
        assert_safe_redirect("https://attacker.example/callback")
    monkeypatch.setenv("ADFLOW_ALLOW_PUBLIC_REDIRECT", "1")
    assert_safe_redirect("https://attacker.example/callback")
    with pytest.raises(ValueError):
        assert_safe_redirect("https://pages.github.io/callback")
