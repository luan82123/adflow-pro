"""Hồi quy QA R11: một tài khoản chỉ có một chiến dịch, kể cả khi chạy lại job cũ."""

import json
import threading
import time

import builder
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
    deadline = time.time() + 6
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


def _prepare_partial(client, app, name: str):
    store = app.extensions["adflow"]["store"]
    accounts = [row["advertiser_id"] for row in store.list_accounts()[:2]]
    token = _csrf(client)
    store.save_wizard_draft(name, _spec(name), name, "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = name
        sess["csrf"] = token
    dry = client.post("/bulk", data={"csrf": token, "enabled": accounts, "dry_run": "1"}, follow_redirects=False)
    dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    dry_job = _wait(store, dry_id)
    failing = next(item for item in dry_job["items"] if item["advertiser_id"] == accounts[0])
    store._write(
        "UPDATE job_items SET overrides_json = ? WHERE id = ?",
        (json.dumps({"campaign_name": name + "-FAIL"}), failing["id"]),
    )
    first = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    first_id = int(first.headers["Location"].rstrip("/").split("/")[-1])
    first_job = _wait(store, first_id)
    assert first_job["status"] in ("partial", "failed", "success")
    return store, accounts, token, dry_id, first_id


def test_followup_then_retry_does_not_duplicate(client, app):
    store, accounts, token, dry_id, first_id = _prepare_partial(client, app, "R11A")
    assert _named(app, store, accounts[0], "R11A-FAIL") == 0
    follow = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    follow_id = int(follow.headers["Location"].rstrip("/").split("/")[-1])
    assert follow_id != first_id
    assert _wait(store, follow_id)["status"] == "success"
    assert _named(app, store, accounts[0], "R11A-FAIL") == 1
    page = client.get(f"/jobs/{first_id}").get_data(as_text=True)
    assert "confirm('Chạy lại các tài khoản lỗi?" in page
    client.post(f"/jobs/{first_id}/retry", data={"csrf": token, "guard_confirm": "1"})
    _wait(store, first_id)
    assert _named(app, store, accounts[0], "R11A-FAIL") == 1
    assert _named(app, store, accounts[1], "R11A") == 1


def test_retry_then_followup_does_not_duplicate(client, app):
    store, accounts, token, dry_id, first_id = _prepare_partial(client, app, "R11B")
    client.post(f"/jobs/{first_id}/retry", data={"csrf": token, "guard_confirm": "1"})
    assert _wait(store, first_id)["status"] == "success"
    assert _named(app, store, accounts[0], "R11B-FAIL") == 1
    before = len(store.list_jobs())
    blocked = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert "chưa có chiến dịch" in blocked.get_data(as_text=True)
    assert len(store.list_jobs()) == before
    assert _named(app, store, accounts[0], "R11B-FAIL") == 1


def test_followup_and_retry_concurrently_create_one_campaign(client, app):
    store, accounts, token, dry_id, first_id = _prepare_partial(client, app, "R11C")
    barrier = threading.Barrier(2)
    errors = []

    def hit(path: str):
        local = app.test_client()
        with local.session_transaction() as sess:
            sess["csrf"] = token
        try:
            barrier.wait(3)
            local.post(path, data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
        except Exception as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=hit, args=(f"/jobs/{dry_id}/run-real",)),
        threading.Thread(target=hit, args=(f"/jobs/{first_id}/retry",)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(8)
    assert not errors
    deadline = time.time() + 6
    while time.time() < deadline:
        if all(job["status"] in ("success", "failed", "partial") for job in store.list_jobs()):
            break
        time.sleep(0.05)
    assert _named(app, store, accounts[0], "R11C-FAIL") == 1


def test_unstick_refuses_a_fresh_pending(client, app):
    store = app.extensions["adflow"]["store"]
    account = store.list_accounts()[0]["advertiser_id"]
    token = _csrf(client)
    store.save_wizard_draft("fresh", _spec("Fresh"), "Fresh", "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = "fresh"
        sess["csrf"] = token
    dry = client.post("/bulk", data={"csrf": token, "enabled": account, "dry_run": "1"}, follow_redirects=False)
    dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    _wait(store, dry_id)
    store.set_setting("launched:fresh", f"pending:{time.time()}")
    store.set_setting("launch_beat:fresh", str(time.time()))
    page = client.post(f"/jobs/{dry_id}/unstick", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert "90 giây" in page.get_data(as_text=True)
    assert store.get_setting("launched:fresh").startswith("pending")
    assert _named(app, store, account, "Fresh") == 0
