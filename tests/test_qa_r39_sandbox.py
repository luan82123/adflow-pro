"""R39: id vừa tạo không bị GET chậm xoá; catalog 404 không huỷ job; identity và xoá chiến dịch."""

import builder
from tests.test_qa_r18 import _csrf, _spec
from tests.test_qa_r37_targeting import _traffic
from tiktok_api import TikTokAPI, TikTokError, operation_status_of

A = "7200000000000002001"


def test_empty_get_keeps_the_campaign_this_job_created(app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    monkeypatch.setattr(TikTokAPI, "campaign_get", lambda self, advertiser_id: {"list": []})
    monkeypatch.setattr(
        TikTokAPI,
        "adgroup_create",
        lambda *args, **kwargs: (_ for _ in ()).throw(TikTokError("interest_category_ids: Shorter than minimum length 1.", code=40002)),
    )
    disabled = []
    real = TikTokAPI.campaign_status_update

    def spy(self, advertiser_id, ids, status):
        disabled.append((list(ids), status))
        return real(self, advertiser_id, ids, status)

    monkeypatch.setattr(TikTokAPI, "campaign_status_update", spy)
    spec = _spec("R39LAG")
    spec["ad"]["display_name"] = "AdFlow"
    spec["ad"]["image_id"] = "img-r39"
    job_id = store.create_job("R39LAG", spec, [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version="r39-lag")
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    item = store.get_job(job_id)["items"][0]
    created = (item.get("result") or {}).get("created") or {}
    assert item["status"] == "failed"
    assert created.get("campaign_id")
    assert "không thuộc" not in (item.get("error") or "").lower()
    claim = store.get_launch_claim("r39-lag", A) or {}
    assert claim.get("campaign_id") == created["campaign_id"]
    assert any(status == "DISABLE" and created["campaign_id"] in ids for ids, status in disabled)


def test_identity_sync_stamps_advertiser_when_the_payload_omits_it(app):
    store = app.extensions["adflow"]["store"]
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())
    row = api.identity_get(A)["identity_list"][0]
    assert "advertiser_id" not in row
    assert any(item.get("advertiser_id") == A for item in store.list_identities(A))


def test_region_404_uses_fallback_and_drops_broad_interest(app, monkeypatch):
    monkeypatch.setenv("ADFLOW_MOCK_TOOL_404", "1")
    store = app.extensions["adflow"]["store"]
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())
    catalog, warning = builder.load_targeting_catalog(store, api, A, "sandbox", "TRAFFIC", ["PLACEMENT_TIKTOK"])
    assert catalog["fallback"] is True
    assert "404" in warning
    spec = _traffic()
    assert builder.apply_platform_targeting(spec, "sandbox", catalog) is None
    assert spec["adgroup"]["location_ids"] == ["1562822"]
    chosen = _traffic()
    chosen["adgroup"]["interest_category_ids"] = ["10"]
    assert builder.apply_platform_targeting(chosen, "sandbox", catalog)


def test_merge_applies_the_mapping_identity_and_the_wizard_has_interest(client):
    merged = builder.merge(builder.empty_spec(), {"identity": "TT_USER|TT2001||1"})
    assert merged["ad"]["identity_id"] == "TT2001"
    assert merged["ad"]["identity_type"] == "TT_USER"
    html = client.get("/campaigns/new").get_data(as_text=True)
    assert 'name="interest_ids"' in html


def test_delete_campaign_is_confirmed_audited_and_trusted_during_get_lag(client, app):
    store = app.extensions["adflow"]["store"]
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())
    campaign = api.campaign_create({"advertiser_id": A, "campaign_name": "R39DEL", "objective_type": "TRAFFIC"})
    campaign_id = campaign["campaign_id"]
    job_id = store.create_job("R39DEL", _spec("R39DEL"), [{"advertiser_id": A, "overrides": {}}], dry_run=True)
    item_id = store.get_job(job_id)["items"][0]["id"]
    store.update_item(item_id, "failed", result={"created": {"campaign_id": campaign_id, "adgroup_id": "", "ad_ids": []}})
    token = _csrf(client, f"/jobs/{job_id}")
    denied = client.post(f"/jobs/{job_id}/campaigns/delete", data={"csrf": token, "advertiser_id": A, "campaign_id": campaign_id})
    assert denied.status_code == 400
    assert "Tôi hiểu thao tác này không hoàn tác được" in denied.get_data(as_text=True)
    page = client.post(
        f"/jobs/{job_id}/campaigns/delete",
        data={"csrf": token, "irreversible": "1", "advertiser_id": A, "campaign_id": campaign_id},
        follow_redirects=True,
    )
    assert "Đã gửi lệnh xoá" in page.get_data(as_text=True)
    assert any(row.get("action") == "campaign_delete" and campaign_id in (row.get("detail") or "") for row in store.recent_audit(10))
    assert operation_status_of({"campaign_id": campaign_id, "operation_status": "DISABLE"}) == "DELETE"
