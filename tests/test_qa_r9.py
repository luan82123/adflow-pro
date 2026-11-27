"""Hồi quy QA R9: một phiên bản mẫu chỉ tạo thật một lần, dù đi từ bulk hay từ trang dry-run."""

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
    deadline = time.time() + 5
    while time.time() < deadline:
        job = store.get_job(job_id)
        if job and job["status"] in ("success", "failed", "partial"):
            return job
        time.sleep(0.05)
    return store.get_job(job_id)


def _bind(client, store, draft_id: str, name: str, token: str) -> None:
    store.save_wizard_draft(draft_id, _spec(name), name, "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = draft_id
        sess["csrf"] = token


def _dry(client, token, account) -> int:
    response = client.post("/bulk", data={"csrf": token, "enabled": account, "dry_run": "1"}, follow_redirects=False)
    return int(response.headers["Location"].rstrip("/").split("/")[-1])


def _named(app, store, account, name) -> int:
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())
    rows = api.campaign_get(account).get("list") or []
    return sum(1 for row in rows if str(row.get("campaign_name") or "") == name or str(row.get("campaign_name") or "").startswith(name + " #"))


def test_bulk_then_run_real_creates_one_set(client, app):
    store = app.extensions["adflow"]["store"]
    account = store.list_accounts()[0]["advertiser_id"]
    token = _csrf(client)
    _bind(client, store, "seq-bulk", "SeqBulk", token)
    dry_id = _dry(client, token, account)
    assert _wait(store, dry_id)["status"] == "success"
    real = client.post("/bulk", data={"csrf": token, "enabled": account, "action": "run", "guard_confirm": "1"}, follow_redirects=False)
    real_id = int(real.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, real_id)["status"] == "success"
    again = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    assert again.headers["Location"].rstrip("/").endswith(str(dry_id))
    assert _named(app, store, account, "SeqBulk") == 1
    page = client.get(f"/jobs/{dry_id}").get_data(as_text=True)
    assert "Tạo thật cho các TK đạt" not in page
    assert f"/jobs/{real_id}" in page


def test_run_real_then_bulk_creates_one_set(client, app):
    store = app.extensions["adflow"]["store"]
    account = store.list_accounts()[0]["advertiser_id"]
    token = _csrf(client)
    _bind(client, store, "seq-job", "SeqJob", token)
    dry_id = _dry(client, token, account)
    assert _wait(store, dry_id)["status"] == "success"
    launched = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    real_id = int(launched.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, real_id)["status"] == "success"
    before = len(store.list_jobs())
    client.post("/bulk", data={"csrf": token, "enabled": account, "action": "run", "guard_confirm": "1"}, follow_redirects=False)
    assert len(store.list_jobs()) == before
    assert _named(app, store, account, "SeqJob") == 1


def test_mixed_concurrent_paths_create_one_campaign(client, app):
    store = app.extensions["adflow"]["store"]
    account = store.list_accounts()[0]["advertiser_id"]
    token = _csrf(client)
    _bind(client, store, "mix", "MixRace", token)
    dry_id = _dry(client, token, account)
    assert _wait(store, dry_id)["status"] == "success"
    before = len([job for job in store.list_jobs() if not job["dry_run"]])
    barrier = threading.Barrier(4)
    errors = []

    def hit(path: str):
        local = app.test_client()
        with local.session_transaction() as sess:
            sess["wizard_draft_id"] = "mix"
            sess["csrf"] = token
        data = {"csrf": token, "action": "run", "enabled": account, "guard_confirm": "1"}
        try:
            barrier.wait(3)
            local.post(path, data=data, follow_redirects=False)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=hit, args=(f"/jobs/{dry_id}/run-real",)) for _ in range(2)]
    threads += [threading.Thread(target=hit, args=("/bulk",)) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(8)
    assert not errors
    created = [job for job in store.list_jobs() if not job["dry_run"]]
    assert len(created) == before + 1
    assert _wait(store, created[-1]["id"])["status"] == "success"
    assert _named(app, store, account, "MixRace") == 1
    assert store.get_setting("launched:mix").isdigit()
