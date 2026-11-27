"""Hồi quy QA R12: response tạo chiến dịch bị mất không được tạo thêm một chiến dịch nữa."""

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
    deadline = time.time() + 8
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


def _dry_and_real(client, app, name: str):
    store = app.extensions["adflow"]["store"]
    account = "7200000000000002001"
    token = _csrf(client)
    store.save_wizard_draft(name, _spec(name), name, "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = name
        sess["csrf"] = token
    dry = client.post("/bulk", data={"csrf": token, "enabled": account, "dry_run": "1"}, follow_redirects=False)
    dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, dry_id)["status"] == "success"
    first = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    first_id = int(first.headers["Location"].rstrip("/").split("/")[-1])
    return store, account, token, dry_id, first_id


def test_request_id_comes_from_version_account_index_and_level():
    spec = _spec("Stable")
    same = builder.payloads("7201", spec, run_key="ver:7201:0")
    again = builder.payloads("7201", spec, run_key="ver:7201:0")
    other_index = builder.payloads("7201", spec, run_key="ver:7201:1")
    other_version = builder.payloads("7201", spec, run_key="other:7201:0")
    assert same["campaign"]["request_id"] == again["campaign"]["request_id"]
    assert same["campaign"]["request_id"] != same["adgroup"]["request_id"]
    assert same["adgroup"]["request_id"] != same["ad"]["request_id"]
    assert same["campaign"]["request_id"] != other_index["campaign"]["request_id"]
    assert same["campaign"]["request_id"] != other_version["campaign"]["request_id"]


def test_timeout_then_every_path_stays_at_one_campaign(client, app):
    store, account, token, dry_id, first_id = _dry_and_real(client, app, "R12TMO")
    first_job = _wait(store, first_id)
    version = store.get_setting(f"job_version:{first_id}")
    assert _named(app, store, account, "R12TMO") == 1
    if first_job["status"] != "success":
        assert store.get_launch_claim(version, account)["status"] in ("unknown", "partial")
        assert "chưa có chiến dịch" in client.get(f"/jobs/{dry_id}").get_data(as_text=True)
        follow = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
        follow_id = int(follow.headers["Location"].rstrip("/").split("/")[-1])
        _wait(store, follow_id)
    else:
        again = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
        assert "chưa có chiến dịch" in again.get_data(as_text=True)
    assert _named(app, store, account, "R12TMO") == 1

    client.post(f"/jobs/{first_id}/retry", data={"csrf": token, "guard_confirm": "1"})
    _wait(store, first_id)
    assert _named(app, store, account, "R12TMO") == 1

    store._write("UPDATE launch_claims SET status = 'unknown' WHERE version_id = ? AND advertiser_id = ?", (version, account))
    store._write("UPDATE jobs SET status = 'running' WHERE id = ?", (first_id,))
    store._write("UPDATE job_items SET status = 'running' WHERE job_id = ?", (first_id,))
    app.extensions["adflow"]["jobs"].resume_incomplete()
    _wait(store, first_id)
    assert _named(app, store, account, "R12TMO") == 1


def test_slow_create_still_makes_one_campaign(client, app):
    store, account, token, dry_id, first_id = _dry_and_real(client, app, "R12SLOWA")
    assert _wait(store, first_id)["status"] == "success"
    assert _named(app, store, account, "R12SLOWA") == 1
    again = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert "chưa có chiến dịch" in again.get_data(as_text=True)
    assert _named(app, store, account, "R12SLOWA") == 1


def test_http_500_after_create_then_followup_stays_at_one(client, app):
    store, account, token, dry_id, first_id = _dry_and_real(client, app, "R12E500")
    first_job = _wait(store, first_id)
    assert _named(app, store, account, "R12E500") == 1
    if first_job["status"] != "success":
        assert store.get_launch_claim(store.get_setting(f"job_version:{first_id}"), account)["status"] in ("unknown", "partial")
        follow = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
        follow_id = int(follow.headers["Location"].rstrip("/").split("/")[-1])
        _wait(store, follow_id)
    assert _named(app, store, account, "R12E500") == 1


def test_failed_followup_can_be_clicked_again(client, app):
    store, account, token, dry_id, first_id = _dry_and_real(client, app, "R12ERR2")
    assert _wait(store, first_id)["status"] == "failed"
    assert _named(app, store, account, "R12ERR2") == 0
    assert "chưa có chiến dịch" in client.get(f"/jobs/{dry_id}").get_data(as_text=True)
    first_follow = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    follow_id = int(first_follow.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, follow_id)["status"] == "failed"
    assert _named(app, store, account, "R12ERR2") == 0
    page = client.get(f"/jobs/{dry_id}").get_data(as_text=True)
    assert "chưa có chiến dịch" in page
    second = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert "Không còn tài khoản chưa có chiến dịch" not in second.get_data(as_text=True)
    deadline = time.time() + 8
    while time.time() < deadline:
        if all(job["status"] in ("success", "failed", "partial") for job in store.list_jobs()):
            break
        time.sleep(0.05)
    assert _named(app, store, account, "R12ERR2") == 1
