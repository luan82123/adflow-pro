"""QA R52: cùng identity/pixel/member trên nhiều tài khoản không được chặn phần còn lại."""

from tests.test_qa_r18 import _csrf
from tiktok_api import TikTokAPI, TikTokError

A1 = "7200000000000002001"
A2 = "7200000000000002002"


def _sync(client):
    return client.post("/sync", data={"csrf": _csrf(client)}, follow_redirects=True)


def _shared(monkeypatch, members=None, shared_identity=True):
    def bc_get(self, page=1, page_size=50):
        return {
            "list": [{"bc_id": "bc-1", "name": "Một"}, {"bc_id": "bc-2", "name": "Hai"}],
            "page_info": {"total_page": 1},
        }

    def bc_asset_get(self, bc_id, asset_type="ADVERTISER", page=1):
        if str(bc_id) == "bc-1":
            return {"list": [{"asset_id": A1, "asset_name": "TK 1", "asset_type": "ADVERTISER"}]}
        if str(bc_id) == "bc-2":
            return {"list": [{"asset_id": A2, "asset_name": "TK 2", "asset_type": "ADVERTISER"}]}
        return {"list": []}

    def advertiser_info(self, advertiser_ids):
        return {"list": [{"advertiser_id": item, "advertiser_name": item, "status": "STATUS_ENABLE", "currency": "VND"} for item in advertiser_ids]}

    def pixel_list(self, advertiser_id):
        return {"pixels": [{"pixel_id": "px-shared", "pixel_name": "Pixel chung", "pixel_code": "PX"}]}

    def identity_get(self, advertiser_id):
        identity_id = "id-shared" if shared_identity else f"id-{advertiser_id}"
        return {"identity_list": [{"identity_id": identity_id, "identity_type": "TT_USER", "display_name": "Shop"}]}

    def bc_member_get(self, bc_id, page=1, page_size=20):
        if members is not None:
            return members
        return {"list": [{"user_id": "u-1", "user_email": "buyer@example.com", "user_role": "ADMIN"}]}

    monkeypatch.setattr(TikTokAPI, "bc_get", bc_get)
    monkeypatch.setattr(TikTokAPI, "bc_asset_get", bc_asset_get)
    monkeypatch.setattr(TikTokAPI, "advertiser_info", advertiser_info)
    monkeypatch.setattr(TikTokAPI, "pixel_list", pixel_list)
    monkeypatch.setattr(TikTokAPI, "identity_get", identity_get)
    monkeypatch.setattr(TikTokAPI, "bc_member_get", bc_member_get)


def test_same_identity_under_two_advertisers_still_saves_members(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]
    _shared(monkeypatch)
    page = _sync(client)
    text = page.get_data(as_text=True)
    assert "UNIQUE constraint" not in text
    assert "Đồng bộ thất bại" not in text
    assert any(row["identity_id"] == "id-shared" for row in store.list_identities(A1))
    assert any(row["identity_id"] == "id-shared" for row in store.list_identities(A2))
    pixel = next(row for row in store.list_pixels() if row["pixel_id"] == "px-shared")
    assert A1 in pixel["linked_advertiser_ids"]
    assert A2 in pixel["linked_advertiser_ids"]
    assert any(row["email"] == "buyer@example.com" for row in store.list_members("bc-1"))
    assert any(row["email"] == "buyer@example.com" for row in store.list_members("bc-2"))


def test_duplicate_primary_keys_do_not_raise(app):
    store = app.extensions["adflow"]["store"]
    store.replace_bcs([{"bc_id": "bc-1", "name": "Một"}, {"bc_id": "bc-1", "name": "Một lần nữa"}])
    assert len(store.list_bcs()) == 1
    store.replace_accounts([
        {"advertiser_id": A1, "bc_id": "bc-1", "name": "TK", "status": "STATUS_ENABLE", "currency": "VND", "balance": 1},
        {"advertiser_id": A1, "bc_id": "bc-1", "name": "TK mới", "status": "STATUS_ENABLE", "currency": "VND", "balance": 2},
    ])
    assert len(store.list_accounts()) == 1
    assert store.list_accounts()[0]["name"] == "TK mới"
    store.replace_pixels([
        {"pixel_id": "px-1", "pixel_name": "P", "advertiser_id": A1, "pixel_code": "P"},
        {"pixel_id": "px-1", "pixel_name": "P", "advertiser_id": A2, "pixel_code": "P"},
    ])
    pixels = [row for row in store.list_pixels() if row["pixel_id"] == "px-1"]
    assert len(pixels) == 1
    assert A1 in pixels[0]["linked_advertiser_ids"] and A2 in pixels[0]["linked_advertiser_ids"]
    store.replace_identities([
        {"identity_id": "id-1", "advertiser_id": A1, "identity_type": "TT_USER", "display_name": "Shop"},
        {"identity_id": "id-1", "advertiser_id": A1, "identity_type": "TT_USER", "display_name": "Shop"},
        {"identity_id": "id-1", "advertiser_id": A2, "identity_type": "TT_USER", "display_name": "Shop"},
    ])
    paired = [row for row in store.list_identities() if row["identity_id"] == "id-1"]
    assert {row["advertiser_id"] for row in paired} == {A1, A2}
    assert len(paired) == 2
    store.replace_members("bc-1", [
        {"user_id": "u-1", "user_email": "a@example.com", "user_role": "ADMIN"},
        {"user_id": "u-1", "user_email": "a@example.com", "user_role": "ADMIN"},
    ])
    store.replace_members("bc-2", [{"user_id": "u-1", "user_email": "a@example.com", "user_role": "ADMIN"}])
    assert len([row for row in store.list_members("bc-1") if row["user_id"] == "u-1"]) == 1
    assert len([row for row in store.list_members("bc-2") if row["user_id"] == "u-1"]) == 1


def test_plain_mock_sync_dedupes_shared_rows(app, client):
    page = _sync(client)
    text = page.get_data(as_text=True)
    assert "Đồng bộ thất bại" not in text
    assert "UNIQUE constraint" not in text
    store = app.extensions["adflow"]["store"]
    shared = [row for row in store.list_identities() if row["identity_id"] == "IDSHARED0001"]
    assert {row["advertiser_id"] for row in shared} == {A1, "7200000000000002003"}
    assert len(shared) == 2
    pixels = [row for row in store.list_pixels() if row["pixel_id"] == "7300000000000003999"]
    assert len(pixels) == 1
    assert A1 in pixels[0]["linked_advertiser_ids"] and "7200000000000002003" in pixels[0]["linked_advertiser_ids"]
    assert len([row for row in store.list_members("7100000000000001001") if row["user_id"] == "8001"]) == 1
    assert len([row for row in store.list_members("7100000000000001002") if row["user_id"] == "8001"]) == 1


def test_identity_section_failure_still_saves_members(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]
    store.replace_identities([
        {"identity_id": "id-old", "advertiser_id": A1, "identity_type": "CUSTOMIZED_USER", "display_name": "Cũ"},
    ])
    _shared(monkeypatch)

    def boom(rows):
        raise RuntimeError("không ghi được danh tính")

    monkeypatch.setattr(store, "replace_identities", boom)
    page = _sync(client)
    text = page.get_data(as_text=True)
    assert "Đồng bộ thất bại" not in text
    assert "Không ghi được" in text
    assert any(row["identity_id"] == "id-old" for row in store.list_identities(A1))
    assert any(row["email"] == "buyer@example.com" for row in store.list_members("bc-1"))


def test_member_junk_list_does_not_wipe_without_a_warning(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]
    _shared(monkeypatch, members={"list": ["x"]}, shared_identity=False)
    store.replace_members("bc-1", [{"user_email": "keep@example.com", "user_role": "ADMIN", "user_id": "1"}])
    page = _sync(client)
    text = page.get_data(as_text=True)
    assert "Đồng bộ thất bại" not in text
    assert "Không đọc được thành viên" in text
    assert any(row["email"] == "keep@example.com" for row in store.list_members("bc-1"))


def test_audit_does_not_store_the_access_token_key(app):
    store = app.extensions["adflow"]["store"]
    store.audit("sync", "lỗi access_token=super-secret Access-Token: super-secret")
    detail = store.recent_audit(1)[0]["detail"]
    assert "access_token=" not in detail
    assert "Access-Token" not in detail
    assert "super-secret" not in detail
