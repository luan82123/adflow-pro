"""Hồi quy QA R10: gỡ launch kẹt và chạy tiếp tài khoản chưa có chiến dịch."""

import time

import builder
from security import hash_password
from tiktok_api import TikTokAPI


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


def _wait(store, job_id: int) -> dict:
    deadline = time.time() + 5
    while time.time() < deadline:
        job = store.get_job(job_id)
        if job and job["status"] in ("success", "failed", "partial"):
            return job
        time.sleep(0.05)
    return store.get_job(job_id)


def _named(app, store, account, name) -> int:
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())
    rows = api.campaign_get(account).get("list") or []
    return sum(1 for row in rows if str(row.get("campaign_name") or "") == name or str(row.get("campaign_name") or "").startswith(name + " #"))


def test_stuck_pending_is_cleared_without_a_new_campaign(client, app):
    store = app.extensions["adflow"]["store"]
    account = store.list_accounts()[0]["advertiser_id"]
    token = _csrf(client)
    store.save_wizard_draft("stuck", _spec("Stuck"), "Stuck", "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = "stuck"
        sess["csrf"] = token
    dry = client.post("/bulk", data={"csrf": token, "enabled": account, "dry_run": "1"}, follow_redirects=False)
    dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, dry_id)["status"] == "success"
    store.set_setting("launched:stuck", f"pending:{time.time()}")
    store.set_setting("launch_beat:stuck", str(time.time()))
    assert store.recover_stuck_launches(90) == []
    fresh = client.post(f"/jobs/{dry_id}/unstick", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert "90 giây" in fresh.get_data(as_text=True)
    assert store.get_setting("launched:stuck").startswith("pending")
    store.set_setting("launched:stuck", f"pending:{time.time() - 200}")
    store.set_setting("launch_beat:stuck", str(time.time() - 200))
    before = len(store.list_jobs())
    cleared = client.post(f"/jobs/{dry_id}/unstick", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert "Đã gỡ trạng thái kẹt" in cleared.get_data(as_text=True)
    assert len(store.list_jobs()) == before
    assert store.get_setting("launched:stuck") == ""
    launched = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    real_id = int(launched.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, real_id)["status"] == "success"
    assert _named(app, store, account, "Stuck") == 1
    store.set_setting("launched:stuck", "pending:1")
    store.set_setting(f"job_version:{real_id}", "stuck")
    linked = store.recover_stuck_launches(0)
    assert any(item.startswith("link:stuck:") for item in linked)
    assert store.get_setting("launched:stuck") == str(real_id)
    assert _named(app, store, account, "Stuck") == 1


def test_staff_cannot_unstick(client, app):
    store = app.extensions["adflow"]["store"]
    store.upsert_user("staff10@x.vn", hash_password("Staff@123"), "staff")
    token = _csrf(client, "/login")
    client.post("/login", data={"csrf": token, "email": "staff10@x.vn", "password": "Staff@123"})
    with client.session_transaction() as sess:
        token = sess["csrf"]
    assert client.post("/jobs/1/unstick", data={"csrf": token, "guard_confirm": "1"}).status_code == 403


def test_followup_real_run_only_covers_accounts_without_a_campaign(client, app):
    store = app.extensions["adflow"]["store"]
    accounts = [row["advertiser_id"] for row in store.list_accounts()[:2]]
    token = _csrf(client)
    store.save_wizard_draft("follow", _spec("Follow"), "Follow", "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = "follow"
        sess["csrf"] = token
    dry = client.post(
        "/bulk",
        data={"csrf": token, "enabled": accounts, "dry_run": "1"},
        follow_redirects=False,
    )
    dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    dry_job = _wait(store, dry_id)
    assert dry_job["status"] == "success"
    second = dry_job["items"][1]
    store.update_item(second["id"], "failed", error="chua dat")
    first_real = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    first_id = int(first_real.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, first_id)["status"] == "success"
    assert _named(app, store, accounts[0], "Follow") == 1
    assert _named(app, store, accounts[1], "Follow") == 0
    client.post(f"/jobs/{dry_id}/retry", data={"csrf": token, "guard_confirm": "1"})
    assert _wait(store, dry_id)["items"][1]["status"] == "success"
    page = client.get(f"/jobs/{dry_id}").get_data(as_text=True)
    assert "chưa có chiến dịch" in page
    second_real = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    second_id = int(second_real.headers["Location"].rstrip("/").split("/")[-1])
    assert second_id != first_id
    assert _wait(store, second_id)["status"] == "success"
    assert _named(app, store, accounts[0], "Follow") == 1
    assert _named(app, store, accounts[1], "Follow") == 1
    blocked = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert "chưa có chiến dịch" in blocked.get_data(as_text=True)
    assert _named(app, store, accounts[0], "Follow") == 1
    assert _named(app, store, accounts[1], "Follow") == 1
