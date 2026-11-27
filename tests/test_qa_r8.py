"""Hồi quy QA R8: run-real không phụ thuộc draft, mỗi lần lưu wizard là một bản."""

import time

import builder
from tiktok_api import TikTokAPI


def _csrf(client, path="/accounts"):
    client.get(path)
    with client.session_transaction() as sess:
        return sess["csrf"]


def _wizard(client, token, name):
    return client.post(
        "/wizard",
        data={
            "csrf": token,
            "action": "use",
            "mode": "manual",
            "identity_mode": "custom",
            "objective": "TRAFFIC",
            "campaign_name": name,
            "ad_texts": "Noi dung",
            "landing_url": "https://shop.example/a",
            "video_id": "vid-1",
            "budget_VND": "300000",
        },
        follow_redirects=False,
    )


def _draft_id(client) -> str:
    with client.session_transaction() as sess:
        return sess.get("wizard_draft_id") or ""


def _wait(store, job_id: int) -> dict:
    deadline = time.time() + 5
    while time.time() < deadline:
        job = store.get_job(job_id)
        if job and job["status"] in ("success", "failed", "partial"):
            return job
        time.sleep(0.05)
    return store.get_job(job_id)


def _dry(client, token, account) -> int:
    response = client.post("/bulk", data={"csrf": token, "enabled": account, "dry_run": "1"}, follow_redirects=False)
    return int(response.headers["Location"].rstrip("/").split("/")[-1])


def _named(app, store, account, name) -> int:
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())
    rows = api.campaign_get(account).get("list") or []
    return sum(1 for row in rows if str(row.get("campaign_name") or "") == name or str(row.get("campaign_name") or "").startswith(name + " #"))


def test_run_real_works_after_the_draft_is_purged(client, app):
    store = app.extensions["adflow"]["store"]
    account = store.list_accounts()[0]["advertiser_id"]
    token = _csrf(client, "/campaigns/new")
    assert _wizard(client, token, "SauPurge").status_code == 302
    dry_id = _dry(client, token, account)
    assert _wait(store, dry_id)["status"] == "success"
    draft_id = _draft_id(client)
    store._write("UPDATE wizard_drafts SET updated_at = ? WHERE id = ?", ("2000-01-01 00:00:00", draft_id))
    assert store.purge_wizard_drafts(24) >= 1
    assert store.get_wizard_draft(draft_id) is None
    launched = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    assert "/jobs/" in launched.headers["Location"]
    real_id = int(launched.headers["Location"].rstrip("/").split("/")[-1])
    assert real_id != dry_id
    assert _wait(store, real_id)["status"] == "success"
    assert _named(app, store, account, "SauPurge") == 1
    again = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert "chưa có chiến dịch" in again.get_data(as_text=True)
    assert _named(app, store, account, "SauPurge") == 1
    page = client.get(f"/jobs/{dry_id}").get_data(as_text=True)
    assert "Tạo thật cho các TK đạt" not in page


def test_two_dry_runs_in_one_session_each_launch_once(client, app):
    store = app.extensions["adflow"]["store"]
    account = store.list_accounts()[0]["advertiser_id"]
    token = _csrf(client, "/campaigns/new")
    _wizard(client, token, "BanA")
    first_draft = _draft_id(client)
    job_a = _dry(client, token, account)
    _wizard(client, token, "BanB")
    second_draft = _draft_id(client)
    assert first_draft and second_draft and first_draft != second_draft
    job_b = _dry(client, token, account)
    assert _wait(store, job_a)["status"] == "success"
    assert _wait(store, job_b)["status"] == "success"
    for job_id, name in ((job_a, "BanA"), (job_b, "BanB")):
        response = client.post(f"/jobs/{job_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
        real_id = int(response.headers["Location"].rstrip("/").split("/")[-1])
        assert _wait(store, real_id)["status"] == "success"
        assert _named(app, store, account, name) == 1


def test_a_new_wizard_run_does_not_launch_the_old_dry_run(client, app):
    store = app.extensions["adflow"]["store"]
    account = store.list_accounts()[0]["advertiser_id"]
    token = _csrf(client, "/campaigns/new")
    _wizard(client, token, "SpecCu")
    old_job = _dry(client, token, account)
    assert _wait(store, old_job)["status"] == "success"
    _wizard(client, token, "SpecMoi")
    launched = client.post("/bulk", data={"csrf": token, "enabled": account, "action": "run", "guard_confirm": "1"}, follow_redirects=False)
    new_id = int(launched.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, new_id)["status"] == "success"
    assert store.get_setting(f"promoted_dry_run:{old_job}") == ""
    page = client.get(f"/jobs/{old_job}").get_data(as_text=True)
    assert ">Tạo thật</button>" in page
    real = client.post(f"/jobs/{old_job}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    real_id = int(real.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, real_id)["status"] == "success"
    assert _named(app, store, account, "SpecCu") == 1
    assert _named(app, store, account, "SpecMoi") == 1
