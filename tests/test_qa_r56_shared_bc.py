"""Một tài khoản thuộc hai Business Center, và lỗi quyền nói tiếng Việt."""

import sqlite3

from security import load_or_create_token_key
from storage import Storage
from tests.test_qa_r18 import _csrf
from tiktok_api import TikTokAPI, TikTokError

HN = "7100000000000001001"
HCM = "7100000000000001002"
SHARED = "7200000000000002001"


def _sync(client):
    return client.post("/sync", data={"csrf": _csrf(client)}, follow_redirects=True)


def test_existing_bc_id_is_seeded_into_the_link_table_once(tmp_path):
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE ad_accounts (advertiser_id TEXT PRIMARY KEY, bc_id TEXT, name TEXT, status TEXT, currency TEXT, balance REAL, raw_json TEXT)"
    )
    conn.execute("INSERT INTO ad_accounts VALUES ('adv-old','bc-9','Cũ','','VND',0,'{}')")
    conn.execute(
        "CREATE TABLE identities (identity_id TEXT PRIMARY KEY, advertiser_id TEXT, identity_type TEXT, display_name TEXT, raw_json TEXT)"
    )
    conn.execute("INSERT INTO identities VALUES ('same','adv-old','CUSTOMIZED_USER','Một','{}')")
    conn.commit()
    conn.close()
    store = Storage(db, load_or_create_token_key(tmp_path / "token.key", ""))
    assert store.list_accounts()[0]["bc_ids"] == ["bc-9"]
    assert any(row["identity_id"] == "same" and row["advertiser_id"] == "adv-old" for row in store.list_identities())
    store._migrate_bc_links()
    assert store._all("SELECT bc_id FROM bc_account_links WHERE advertiser_id = 'adv-old'")[0]["bc_id"] == "bc-9"
    assert len(store._all("SELECT bc_id FROM bc_account_links WHERE advertiser_id = 'adv-old'")) == 1


def test_mock_sync_counts_a_shared_account_on_both_business_centers(app, client):
    page = _sync(client)
    text = page.get_data(as_text=True)
    assert "Đồng bộ thất bại" not in text
    store = app.extensions["adflow"]["store"]
    rows = [row for row in store.list_accounts() if row["advertiser_id"] == SHARED]
    assert len(rows) == 1
    assert rows[0]["bc_ids"] == [HN, HCM]
    assert 'data-bc="7100000000000001001 7100000000000001002"' in text
    hn = sum(1 for row in store.list_accounts() if HN in row["bc_ids"])
    hcm = sum(1 for row in store.list_accounts() if HCM in row["bc_ids"])
    assert f"BC Hà Nội Agency" in text and f"({hn})" in text
    assert f"BC Hồ Chí Minh Performance" in text and f"({hcm})" in text
    assert hn >= 2 and hcm >= 2
    exported = client.post("/export.csv", data={"csrf": _csrf(client)})
    body = exported.data.decode("utf-8-sig")
    assert "business_centers" in body
    assert "BC Hà Nội Agency" in body and "BC Hồ Chí Minh Performance" in body


def test_failed_asset_read_keeps_that_bc_links_and_names_the_center(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]
    before = {row["advertiser_id"] for row in store.list_accounts() if HN in row["bc_ids"]}
    assert SHARED in before
    original = TikTokAPI.bc_asset_get

    def bc_asset_get(self, bc_id, asset_type="ADVERTISER", page=1):
        if str(bc_id) == HN:
            raise TikTokError("No permission to list assets", code=40001, request_id="req-asset-1")
        return original(self, bc_id, asset_type, page)

    monkeypatch.setattr(TikTokAPI, "bc_asset_get", bc_asset_get)
    text = _sync(client).get_data(as_text=True)
    assert "Đồng bộ thất bại" not in text
    assert "BC Hà Nội Agency" in text
    assert HN in text
    assert "quyền Admin" in text
    assert "Mã hỗ trợ" in text
    assert "40001" in text
    assert "request_id=req-asset-1" in text
    after = {row["advertiser_id"] for row in store.list_accounts() if HN in row["bc_ids"]}
    assert before <= after


def test_two_permission_failures_are_both_named(app, client, monkeypatch):
    original = TikTokAPI.bc_asset_get

    def bc_asset_get(self, bc_id, asset_type="ADVERTISER", page=1):
        if str(bc_id) in {HN, HCM}:
            raise TikTokError("missing scope for asset", code=40002, request_id=f"req-{bc_id[-1]}")
        return original(self, bc_id, asset_type, page)

    monkeypatch.setattr(TikTokAPI, "bc_asset_get", bc_asset_get)
    text = _sync(client).get_data(as_text=True)
    assert "BC Hà Nội Agency" in text
    assert "BC Hồ Chí Minh Performance" in text
    assert HN in text and HCM in text
    assert "request_id=req-1" in text and "request_id=req-2" in text
    assert "quyền Admin" in text


def test_parameter_40002_is_not_called_a_permission_problem(app, client, monkeypatch):
    def bc_asset_get(self, bc_id, asset_type="ADVERTISER", page=1):
        raise TikTokError("page_size invalid", code=40002, request_id="req-param")

    monkeypatch.setattr(TikTokAPI, "bc_asset_get", bc_asset_get)
    text = _sync(client).get_data(as_text=True)
    assert "40002" in text
    assert "page_size invalid" in text
    assert "quyền Admin" not in text


def test_empty_asset_list_replaces_only_that_bc(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]
    original = TikTokAPI.bc_asset_get

    def bc_asset_get(self, bc_id, asset_type="ADVERTISER", page=1):
        if str(bc_id) == HN:
            return {"list": [], "page_info": {"total_page": 1}}
        return original(self, bc_id, asset_type, page)

    monkeypatch.setattr(TikTokAPI, "bc_asset_get", bc_asset_get)
    assert "Đồng bộ thất bại" not in _sync(client).get_data(as_text=True)
    shared = next(row for row in store.list_accounts() if row["advertiser_id"] == SHARED)
    assert HN not in shared["bc_ids"]
    assert HCM in shared["bc_ids"]
    assert not any(HN in row["bc_ids"] for row in store.list_accounts())


def test_token_only_account_keeps_its_owner_business_center(app, client, monkeypatch):
    """Không có trong /bc/asset/get/ nhưng advertiser/info trả owner_bc_id."""
    import builder

    owner = "bc-owner"
    orphan = "7200000000000002999"
    monkeypatch.setattr("app._token_advertiser_ids", lambda store, mode=None: [orphan])
    monkeypatch.setattr(
        TikTokAPI,
        "bc_get",
        lambda self, page=1, page_size=50: {"list": [{"bc_id": owner, "name": "BC Chủ"}], "page_info": {"total_page": 1}},
    )
    monkeypatch.setattr(
        TikTokAPI,
        "bc_asset_get",
        lambda self, bc_id, asset_type="ADVERTISER", page=1: {"list": [], "page_info": {"total_page": 1}},
    )
    monkeypatch.setattr(
        TikTokAPI,
        "advertiser_info",
        lambda self, advertiser_ids: {
            "list": [{
                "advertiser_id": orphan,
                "name": "Chỉ trên token",
                "owner_bc_id": owner,
                "status": "STATUS_ENABLE",
                "currency": "VND",
            }]
        },
    )
    monkeypatch.setattr(TikTokAPI, "pixel_list", lambda self, advertiser_id: {"pixels": []})
    monkeypatch.setattr(TikTokAPI, "identity_get", lambda self, advertiser_id: {"identity_list": []})
    monkeypatch.setattr(TikTokAPI, "bc_member_get", lambda self, bc_id, page=1, page_size=20: {"list": []})
    text = _sync(client).get_data(as_text=True)
    store = app.extensions["adflow"]["store"]
    rows = [row for row in store.list_accounts() if row["advertiser_id"] == orphan]
    assert len(rows) == 1
    row = rows[0]
    assert row["bc_id"] == owner
    assert owner in row["bc_ids"]
    assert 'data-bc="bc-owner"' in text
    assert "BC Chủ" in text and "(1)" in text
    accounts = {item["advertiser_id"]: item for item in store.list_accounts()}
    launched = {"advertiser_id": orphan, "bc_id": accounts[orphan]["bc_id"]}
    spec = builder.template_to_spec(builder.form_to_template({
        "objective": "GMV_MAX",
        "store_id": "store-1",
        "roas_bid": "2.5",
        "campaign_name": "Giữ BC",
        "budget_VND": "500000",
    }))
    assert builder.payloads(orphan, spec, bc_id=launched["bc_id"])["campaign"]["store_authorized_bc_id"] == owner


def test_owner_bc_survives_when_other_business_centers_sync(app, client, monkeypatch):
    """Chỉ có trên token / owner_bc_id, không nằm trong asset/get của BC đó. BC khác vẫn đồng bộ."""
    owner = "bc-owner"
    other = "bc-other"
    orphan = "7200000000000002888"
    kept = "7200000000000002777"
    monkeypatch.setattr("app._token_advertiser_ids", lambda store, mode=None: [orphan, kept])
    monkeypatch.setattr(
        TikTokAPI,
        "bc_get",
        lambda self, page=1, page_size=50: {
            "list": [{"bc_id": owner, "name": "BC Chủ"}, {"bc_id": other, "name": "BC Khác"}],
            "page_info": {"total_page": 1},
        },
    )

    def bc_asset_get(self, bc_id, asset_type="ADVERTISER", page=1):
        if str(bc_id) == other:
            return {"list": [{"asset_id": kept, "asset_name": "TK khác", "asset_type": "ADVERTISER"}], "page_info": {"total_page": 1}}
        return {"list": [], "page_info": {"total_page": 1}}

    monkeypatch.setattr(TikTokAPI, "bc_asset_get", bc_asset_get)

    def advertiser_info(self, advertiser_ids):
        return {"list": [
            {"advertiser_id": orphan, "name": "Chỉ owner", "owner_bc_id": owner, "status": "STATUS_ENABLE", "currency": "VND"},
            {"advertiser_id": kept, "name": "TK khác", "status": "STATUS_ENABLE", "currency": "VND"},
        ]}

    monkeypatch.setattr(TikTokAPI, "advertiser_info", advertiser_info)
    monkeypatch.setattr(TikTokAPI, "pixel_list", lambda self, advertiser_id: {"pixels": []})
    monkeypatch.setattr(TikTokAPI, "identity_get", lambda self, advertiser_id: {"identity_list": []})
    monkeypatch.setattr(TikTokAPI, "bc_member_get", lambda self, bc_id, page=1, page_size=20: {"list": []})
    text = _sync(client).get_data(as_text=True)
    store = app.extensions["adflow"]["store"]
    row = next(item for item in store.list_accounts() if item["advertiser_id"] == orphan)
    assert row["name"] == "Chỉ owner"
    assert row["bc_id"] == owner
    assert owner in row["bc_ids"]
    assert any(item["advertiser_id"] == kept and other in item["bc_ids"] for item in store.list_accounts())
    assert 'data-bc="bc-owner"' in text


def test_failed_asset_read_keeps_primary_bc_when_there_is_no_link_row(app, client, monkeypatch):
    store = app.extensions["adflow"]["store"]
    adv = "7200000000000002002"
    store._conn.execute("UPDATE ad_accounts SET bc_id = ? WHERE advertiser_id = ?", (HN, adv))
    store._conn.execute("DELETE FROM bc_account_links WHERE advertiser_id = ?", (adv,))
    store._conn.commit()
    original = TikTokAPI.bc_asset_get

    def bc_asset_get(self, bc_id, asset_type="ADVERTISER", page=1):
        if str(bc_id) == HN:
            raise TikTokError("asset down", code=40002, request_id="req-down")
        return original(self, bc_id, asset_type, page)

    monkeypatch.setattr(TikTokAPI, "bc_asset_get", bc_asset_get)

    def advertiser_info(self, advertiser_ids):
        return {"list": [
            {"advertiser_id": str(item), "name": "Tên mới", "status": "STATUS_ENABLE", "currency": "VND"}
            for item in advertiser_ids
        ]}

    monkeypatch.setattr(TikTokAPI, "advertiser_info", advertiser_info)
    text = _sync(client).get_data(as_text=True)
    row = next(item for item in store.list_accounts() if item["advertiser_id"] == adv)
    assert row["name"] == "Tên mới"
    assert row["bc_id"] == HN
    assert HN in row["bc_ids"]
    assert HN in text
    assert 'data-bc=""' not in text.split(adv)[0][-80:]


def test_create_job_dedupes_advertiser_ids_and_keeps_order(app, client):
    from tests.test_adflow import valid_spec

    store = app.extensions["adflow"]["store"]
    first, second = "7200000000000002001", "7200000000000002002"
    job_id = store.create_job(
        "trùng",
        {"campaign": {"campaign_name": "x"}},
        [
            {"advertiser_id": first, "overrides": {"n": 1}},
            {"advertiser_id": second, "overrides": {"n": 2}},
            {"advertiser_id": first, "overrides": {"n": 3}},
        ],
        dry_run=True,
    )
    assert [row["advertiser_id"] for row in store.get_job(job_id)["items"]] == [first, second]
    store.save_wizard_draft("dup", valid_spec(), "dup", "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = "dup"
        sess["csrf"] = "tok"
    created = client.post(
        "/bulk",
        data={"csrf": "tok", "dry_run": "1", "job_name": "Hai lần", "enabled": [first, first, second]},
        follow_redirects=False,
    )
    assert created.status_code == 302
    posted = int(created.headers["Location"].rstrip("/").split("/")[-1])
    assert [row["advertiser_id"] for row in store.get_job(posted)["items"]] == [first, second]


def test_invalid_token_asks_to_reconnect_not_for_admin(app, client, monkeypatch):
    monkeypatch.setattr(
        TikTokAPI,
        "bc_get",
        lambda self, page=1, page_size=50: {"list": [{"bc_id": "bc-1", "name": "Một"}], "page_info": {"total_page": 1}},
    )
    monkeypatch.setattr(
        TikTokAPI,
        "bc_asset_get",
        lambda self, bc_id, asset_type="ADVERTISER", page=1: {"list": [], "page_info": {"total_page": 1}},
    )

    def bc_member_get(self, bc_id, page=1, page_size=20):
        raise TikTokError("Access token is invalid", code=40105, request_id="req-token-1")

    monkeypatch.setattr(TikTokAPI, "bc_member_get", bc_member_get)
    monkeypatch.setattr(TikTokAPI, "advertiser_info", lambda self, advertiser_ids: {"list": []})
    monkeypatch.setattr(TikTokAPI, "pixel_list", lambda self, advertiser_id: {"pixels": []})
    monkeypatch.setattr(TikTokAPI, "identity_get", lambda self, advertiser_id: {"identity_list": []})
    text = _sync(client).get_data(as_text=True)
    assert "40105" in text
    assert "Mã hỗ trợ" in text
    assert "request_id=req-token-1" in text
    assert "Kết nối lại" in text
    assert "quyền Admin" not in text
    assert "access_token" not in text.lower()


def test_pixel_dropdown_lists_every_linked_business_center(app, client):
    page = client.get("/assets/pixels")
    text = page.get_data(as_text=True)
    assert 'data-bcs="' in text
    assert "7100000000000001001" in text and "7100000000000001002" in text
    start = text.find('value="7300000000000003999"')
    assert start > 0
    option = text[text.rfind("<option", 0, start): text.find("</option>", start)]
    assert "7100000000000001001" in option and "7100000000000001002" in option
    assert "dataset.bcs" in text
