"""QA R16: Chạy lại không được kẹt giữa hai lần ghi, và thông báo độ dài tên đúng cách đếm."""

import unicodedata

import builder

A = "7200000000000002001"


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


def _wait(store, job_id: int, want: str = "") -> dict:
    import time

    deadline = time.time() + 8
    while time.time() < deadline:
        job = store.get_job(job_id)
        if want:
            if job and job["status"] == want:
                return job
        elif job and job["status"] in ("success", "failed", "partial"):
            return job
        time.sleep(0.05)
    return store.get_job(job_id)


def _fail_then_stick_pending(client, app, name: str):
    store = app.extensions["adflow"]["store"]
    token = _csrf(client)
    store.save_wizard_draft(name, _spec(name + "FAIL"), name, "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = name
        sess["csrf"] = token
    dry = client.post("/bulk", data={"csrf": token, "enabled": A, "dry_run": "1"}, follow_redirects=False)
    dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, dry_id)["status"] == "success"
    real = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    real_id = int(real.headers["Location"].rstrip("/").split("/")[-1])
    failed = _wait(store, real_id)
    assert failed["status"] == "failed"
    store._write("UPDATE job_items SET status = 'pending', error = NULL WHERE job_id = ?", (real_id,))
    assert store.get_job(real_id)["status"] == "failed"
    assert store.get_job(real_id)["items"][0]["status"] == "pending"
    return store, token, dry_id, real_id


def test_resume_and_retry_pick_up_a_pending_item_on_a_finished_job(client, app):
    store, token, _dry_id, real_id = _fail_then_stick_pending(client, app, "R16RESUME")
    app.extensions["adflow"]["jobs"].resume_incomplete()
    assert _wait(store, real_id, "success")["status"] == "success"

    store, token, _dry_id, real_id = _fail_then_stick_pending(client, app, "R16RETRY")
    client.post(f"/jobs/{real_id}/retry", data={"csrf": token, "guard_confirm": "1"})
    assert _wait(store, real_id, "success")["status"] == "success"


def test_followup_requeues_a_stuck_pending_item(client, app):
    store, token, dry_id, real_id = _fail_then_stick_pending(client, app, "R16FOLLOW")
    page = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    text = page.get_data(as_text=True)
    assert "Đang chạy lại tài khoản bị kẹt." in text
    assert "Không còn tài khoản chưa có chiến dịch" not in text
    assert _wait(store, real_id, "success")["status"] == "success"


def test_name_message_matches_non_ascii_weight_and_nfc():
    errors = builder.validate(_spec("ệ" * 252))
    assert any("ký tự có dấu" in item and "Hán, Nhật, Hàn và emoji tính 2" in item for item in errors)
    assert not any("chữ Hán, Nhật và emoji tính 2" in item for item in errors)
    nfd = unicodedata.normalize("NFD", "ệ")
    assert nfd != "ệ"
    assert builder.name_weight(nfd) == builder.name_weight("ệ") == 2


def test_unknown_claim_uses_recheck_label(client, app, monkeypatch):
    monkeypatch.setenv("ADFLOW_MOCK_GET_FAULT", "all")
    store = app.extensions["adflow"]["store"]
    token = _csrf(client)
    store.save_wizard_draft("R16UNK", _spec("R16UNK"), "R16UNK", "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = "R16UNK"
        sess["csrf"] = token
    dry = client.post("/bulk", data={"csrf": token, "enabled": A, "dry_run": "1"}, follow_redirects=False)
    dry_id = int(dry.headers["Location"].rstrip("/").split("/")[-1])
    assert _wait(store, dry_id)["status"] == "success"
    real = client.post(f"/jobs/{dry_id}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=False)
    real_id = int(real.headers["Location"].rstrip("/").split("/")[-1])
    created = _wait(store, real_id)
    assert created["status"] == "success"
    assert created["items"][0]["result"].get("unconfirmed") is True
    version = store.get_setting(f"job_version:{real_id}")
    assert store.get_launch_claim(version, A)["status"] == "unknown"
    monkeypatch.delenv("ADFLOW_MOCK_GET_FAULT", raising=False)
    page = client.get(f"/jobs/{dry_id}").get_data(as_text=True)
    assert "Đối soát lại 1 TK" in page
    assert "TK chưa có" not in page
