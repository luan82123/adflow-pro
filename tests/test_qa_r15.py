"""QA R15: lỗi đọc sau khi tạo không được khoá claim, và grace áp cho cả 3 level."""

import time

import builder
from bulk import object_marker, stamped_name
from tiktok_api import TikTokAPI, TikTokError

A = "7200000000000002001"
B = "7200000000000002002"


def _csrf(client, path="/accounts"):
    client.get(path)
    with client.session_transaction() as sess:
        return sess["csrf"]


def _spec(name: str) -> dict:
    spec = builder.empty_spec()
    spec["campaign"]["campaign_name"] = name
    spec["campaign"]["objective_type"] = "TRAFFIC"
    spec["adgroup"]["adgroup_name"] = "Nhom"
    spec["ad"]["ad_texts"] = ["x"]
    spec["ad"]["display_name"] = "AdFlow"
    spec["ad"]["identity_type"] = "CUSTOMIZED_USER"
    spec["ad"]["video_id"] = "v"
    spec["ad"]["landing_page_url"] = "https://example.com"
    spec["campaign"]["budget"] = 300000
    spec["adgroup"]["budget"] = 300000
    return spec


def _api(app, store) -> TikTokAPI:
    return TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())


def _wait(store, job_id: int) -> dict:
    deadline = time.time() + 8
    while time.time() < deadline:
        job = store.get_job(job_id)
        if job and job["status"] in ("success", "failed", "partial"):
            return job
        time.sleep(0.05)
    return store.get_job(job_id)


def _counts(app, store, account: str, name: str) -> tuple[int, int, int]:
    api = _api(app, store)
    campaigns = [row for row in (api.campaign_get(account).get("list") or []) if str(row.get("campaign_name") or "").startswith(name + " #")]
    cids = {row.get("campaign_id") for row in campaigns}
    groups = [row for row in (api.adgroup_get(account).get("list") or []) if row.get("campaign_id") in cids]
    gids = {row.get("adgroup_id") for row in groups}
    ads = [row for row in (api.ad_get(account).get("list") or []) if row.get("adgroup_id") in gids]
    return len(campaigns), len(groups), len(ads)


def _launch(client, app, name: str):
    store = app.extensions["adflow"]["store"]
    token = _csrf(client)
    store.save_wizard_draft(name, _spec(name), name, "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = name
        sess["csrf"] = token
    dry = client.post("/bulk", data={"csrf": token, "enabled": A, "dry_run": "1"}, follow_redirects=False)
    dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, dry_id)["status"] == "success"
    real = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    real_id = int(real.headers["Location"].rstrip("/").split("/")[-1])
    return store, token, dry_id, real_id


def test_read_error_after_create_stays_unknown_and_retry_does_not_create(client, app, monkeypatch):
    monkeypatch.setenv("ADFLOW_MOCK_DEDUPE", "0")
    monkeypatch.setenv("ADFLOW_MOCK_GET_FAULT", "all")
    store, token, dry_id, real_id = _launch(client, app, "R15READ")
    job = _wait(store, real_id)
    version = store.get_setting(f"job_version:{real_id}")
    assert job["status"] == "success"
    assert job["items"][0]["result"].get("unconfirmed") is True
    assert "chưa xác nhận" in (job["items"][0]["result"].get("warning") or "")
    assert store.get_launch_claim(version, A)["status"] == "unknown"
    monkeypatch.delenv("ADFLOW_MOCK_GET_FAULT", raising=False)
    assert _counts(app, store, A, "R15READ") == (1, 1, 1)
    monkeypatch.setenv("ADFLOW_MOCK_GET_FAULT", "all")
    client.post(f"/jobs/{real_id}/retry", data={"csrf": token, "guard_confirm": "1"})
    retried = _wait(store, real_id)
    assert "lượt khác" not in (retried["items"][0]["error"] or "")
    assert store.get_launch_claim(version, A)["status"] == "unknown"
    follow = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert "Không còn tài khoản chưa có chiến dịch" not in follow.get_data(as_text=True)
    _wait(store, real_id)
    for row in store.list_jobs():
        if row["status"] not in ("success", "failed", "partial"):
            _wait(store, row["id"])
    monkeypatch.delenv("ADFLOW_MOCK_GET_FAULT", raising=False)
    assert _counts(app, store, A, "R15READ") == (1, 1, 1)
    client.post(f"/jobs/{real_id}/retry", data={"csrf": token, "guard_confirm": "1"})
    assert _wait(store, real_id)["status"] == "success"
    assert store.get_launch_claim(version, A)["status"] == "created"
    assert _counts(app, store, A, "R15READ") == (1, 1, 1)


def test_inflight_grace_covers_adgroup_and_ad(app, monkeypatch):
    monkeypatch.setenv("ADFLOW_MOCK_DEDUPE", "0")
    monkeypatch.setenv("ADFLOW_INFLIGHT_GRACE", "2")
    store = app.extensions["adflow"]["store"]
    api = _api(app, store)

    def seed(name: str, level: str):
        version = f"d{name}"
        campaign_name = stamped_name(name, object_marker(version, A, 0, "campaign"))
        adgroup_name = stamped_name("Nhom", object_marker(version, A, 0, "adgroup"))
        ad_name = stamped_name(name, object_marker(version, A, 0, "ad"))
        campaign = api.campaign_create({"advertiser_id": A, "campaign_name": campaign_name, "objective_type": "TRAFFIC", "request_id": f"c-{name}"})
        adgroup = api.adgroup_create({"advertiser_id": A, "campaign_id": campaign["campaign_id"], "adgroup_name": adgroup_name, "request_id": f"g-{name}"})
        ad = None
        if level == "ad":
            ad = api.ad_create({"advertiser_id": A, "adgroup_id": adgroup["adgroup_id"], "ad_name": ad_name, "request_id": f"a-{name}"})
        return version, campaign, adgroup, ad

    version, campaign, adgroup, _ad = seed("R15AG", "adgroup")
    hidden = {"adgroup": 0}
    original_group = TikTokAPI.adgroup_get

    def hide_group(self, advertiser_id: str):
        hidden["adgroup"] += 1
        data = original_group(self, advertiser_id)
        if hidden["adgroup"] == 1:
            data = dict(data)
            data["list"] = [row for row in data.get("list") or [] if row.get("adgroup_id") != adgroup["adgroup_id"]]
        return data

    monkeypatch.setattr(TikTokAPI, "adgroup_get", hide_group)
    job_id = store.create_job("R15AG", _spec("R15AG"), [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version=version)
    store._write(
        "INSERT INTO launch_claims (version_id, advertiser_id, status, job_id, campaign_id, adgroup_id, updated_at) VALUES (?,?, 'pending', ?, ?, '', ?)",
        (version, A, job_id, campaign["campaign_id"], time.strftime("%Y-%m-%d %H:%M:%S")),
    )
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    assert store.get_job(job_id)["items"][0]["result"]["created"]["adgroup_id"] == str(adgroup["adgroup_id"])
    assert _counts(app, store, A, "R15AG") == (1, 1, 1)
    monkeypatch.undo()

    monkeypatch.setenv("ADFLOW_MOCK_DEDUPE", "0")
    monkeypatch.setenv("ADFLOW_INFLIGHT_GRACE", "2")
    version, campaign, adgroup, ad = seed("R15AD", "ad")
    hidden_ad = {"n": 0}
    original_ad = TikTokAPI.ad_get

    def hide_ad(self, advertiser_id: str):
        hidden_ad["n"] += 1
        data = original_ad(self, advertiser_id)
        if hidden_ad["n"] == 1:
            data = dict(data)
            data["list"] = [row for row in data.get("list") or [] if row.get("ad_id") != ad["ad_id"]]
        return data

    monkeypatch.setattr(TikTokAPI, "ad_get", hide_ad)
    job_id = store.create_job("R15AD", _spec("R15AD"), [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version=version)
    store._write(
        "INSERT INTO launch_claims (version_id, advertiser_id, status, job_id, campaign_id, adgroup_id, ad_id, updated_at) VALUES (?,?, 'pending', ?, ?, ?, '', ?)",
        (version, A, job_id, campaign["campaign_id"], adgroup["adgroup_id"], time.strftime("%Y-%m-%d %H:%M:%S")),
    )
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    assert store.get_job(job_id)["items"][0]["result"]["created"]["ad_ids"] == [str(ad["ad_id"])]
    assert _counts(app, store, A, "R15AD") == (1, 1, 1)


def test_second_reconcile_error_does_not_create(app, monkeypatch):
    monkeypatch.setenv("ADFLOW_MOCK_DEDUPE", "0")
    monkeypatch.setenv("ADFLOW_INFLIGHT_GRACE", "2")
    store = app.extensions["adflow"]["store"]
    seen = {"n": 0}
    original = TikTokAPI.campaign_get

    def fail_second(self, advertiser_id: str):
        seen["n"] += 1
        if seen["n"] == 1:
            return {"list": [], "page_info": {"total_page": 1}}
        raise TikTokError("HTTP 500", code=500, ambiguous=True)

    monkeypatch.setattr(TikTokAPI, "campaign_get", fail_second)
    name = "R15GET2"
    version = f"d{name}"
    job_id = store.create_job(name, _spec(name), [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version=version)
    store._write(
        "INSERT INTO launch_claims (version_id, advertiser_id, status, job_id, campaign_id, updated_at) VALUES (?,?, 'pending', ?, '', ?)",
        (version, A, job_id, time.strftime("%Y-%m-%d %H:%M:%S")),
    )
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    job = store.get_job(job_id)
    assert job["status"] == "failed"
    assert "Chưa tạo thêm" in (job["items"][0]["error"] or "")
    assert store.get_launch_claim(version, A)["status"] == "unknown"
    assert seen["n"] >= 2
    monkeypatch.undo()
    assert _counts(app, store, A, name) == (0, 0, 0)


def test_bmp_emoji_counts_as_two():
    assert builder.name_weight("❤") == 2
    assert builder.name_weight("⭐") == 2
    assert builder.name_weight("A\ufe0f") == 3
    assert any("502" in item for item in builder.validate(_spec("❤" * 252)))
    assert any("502" in item for item in builder.validate(_spec("⭐" * 252)))
    assert not any("502" in item for item in builder.validate(_spec("❤" * 251)))


def test_resolve_only_updates_a_conflict_on_this_job(client, app):
    store = app.extensions["adflow"]["store"]
    token = _csrf(client)
    name = "R15RES"
    store.save_wizard_draft(name, _spec(name), name, "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = name
        sess["csrf"] = token
    dry = client.post("/bulk", data={"csrf": token, "enabled": A, "dry_run": "1"}, follow_redirects=False)
    dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    _wait(store, dry_id)
    real = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    real_id = int(real.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, real_id)["status"] == "success"
    version = store.get_setting(f"job_version:{real_id}")
    store._write("UPDATE launch_claims SET status = 'pending' WHERE version_id = ? AND advertiser_id = ?", (version, A))
    campaign_id = store.get_launch_claim(version, A)["campaign_id"]
    blocked = client.post(
        f"/jobs/{real_id}/resolve",
        data={"csrf": token, "advertiser_id": A, "campaign_id": campaign_id},
        follow_redirects=True,
    )
    assert "Đã ghi nhận ID" not in blocked.get_data(as_text=True)
    assert store.get_launch_claim(version, A)["status"] == "pending"
    stranger = client.post(
        f"/jobs/{real_id}/resolve",
        data={"csrf": token, "advertiser_id": B, "campaign_id": campaign_id},
        follow_redirects=True,
    )
    assert "Đã ghi nhận ID" not in stranger.get_data(as_text=True)
    assert store.get_launch_claim(version, B) is None
    store._write("UPDATE launch_claims SET status = 'conflict' WHERE version_id = ? AND advertiser_id = ?", (version, A))
    saved = client.post(
        f"/jobs/{real_id}/resolve",
        data={"csrf": token, "advertiser_id": A, "campaign_id": campaign_id},
        follow_redirects=True,
    )
    assert "Đã ghi nhận ID" in saved.get_data(as_text=True)
    assert store.get_launch_claim(version, A)["status"] in ("partial", "created")
