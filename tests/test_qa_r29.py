"""QA R29: quét file lớn không giữ GIL, Bật lại chạy tick ngay, tắt hụt được kéo lại trong cùng tick."""

import socket
import threading
import time
import urllib.request

from tests.test_qa_r18 import _box, _csrf, _spec
from tests.test_qa_r25 import A, _api, _bodies, _launch, _names
from app import _magic_ok


def _port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def test_healthz_responds_during_a_50mb_scan(app):
    port = _port()
    threading.Thread(
        target=lambda: app.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False),
        daemon=True,
    ).start()
    deadline = time.time() + 5
    while time.time() < deadline:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=0.5)
            break
        except Exception:
            time.sleep(0.05)
    else:
        raise AssertionError("server không lên")
    payload = b"<x" * (25 * 1024 * 1024)
    blob = _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + _box(b"mdat", b"\x00" * 8) + _box(b"free", payload)
    holder: dict = {}

    def scan():
        holder["ok"] = _magic_ok("big.mp4", blob)

    worker = threading.Thread(target=scan)
    worker.start()
    time.sleep(0.15)
    assert worker.is_alive()
    started = time.perf_counter()
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=0.5) as response:
        assert response.status == 200
        assert response.read()
    assert time.perf_counter() - started < 0.5
    worker.join(60)
    assert holder.get("ok") is True


def test_reenable_ticks_immediately_and_the_page_shows_when_it_finishes(app, client):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    api.campaign_status_update(A, [camp["campaign_id"]], "DISABLE")
    store.update_job_status(job["id"], "cancelled")
    store.set_setting(f"job_cancel:{job['id']}", "1")
    store._write("UPDATE job_items SET result_json = '{}' WHERE job_id = ?", (job["id"],))
    store._write("UPDATE launch_claims SET campaign_id = '', adgroup_id = '', ad_id = '' WHERE version_id = ?", ("r25",))
    store.schedule_late_reconcile(
        "r25", A, job["id"], 0, "manual", _bodies(camp, group, ad, "ENABLE"), {}, False, 60,
    )
    store._write(
        "UPDATE late_reconcile SET phase = 'tail', next_at = '2099-01-01 00:00:00' WHERE version_id = ?",
        ("r25",),
    )
    page = client.post(f"/jobs/{job['id']}/reenable", data={"csrf": _csrf(client)}, follow_redirects=True)
    assert "2099" not in str((store.get_late_reconcile("r25", A) or {}).get("next_at") or "")
    assert _names(api)[0]["operation_status"] == "ENABLE"
    done = client.get(f"/api/jobs/{job['id']}").get_json()
    assert done["reenable_state"] == "done"
    assert done["reenable_note"] == "Đã bật lại xong."
    assert "reenable-note" in page.get_data(as_text=True)
    store.schedule_late_reconcile(
        "r25", A, job["id"], 0, "manual",
        {"mode": "manual", "campaign": {"campaign_name": "KHONG-CO", "operation_status": "ENABLE"}, "adgroup": {}, "ad": {}},
        {}, False, 60,
    )
    store._write("UPDATE late_reconcile SET phase = 'tail', next_at = '2099-01-01 00:00:00', arm_enable = 0 WHERE version_id = ?", ("r25",))
    waiting = client.post(f"/jobs/{job['id']}/reenable", data={"csrf": _csrf(client)}, follow_redirects=True)
    assert "Đã giao cho đối soát trễ" in waiting.get_data(as_text=True)
    late = store.get_late_reconcile("r25", A)
    assert "2099" not in str(late.get("next_at") or "")
    body = client.get(f"/api/jobs/{job['id']}").get_json()
    assert body["reenable_state"] == "pending"
    assert "Đang bật lại" in body["reenable_note"]


def test_pending_live_claim_is_not_disabled(app):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    store.set_setting(f"job_cancel:{job['id']}", "1")
    live = store.create_job("R29LIVE", _spec("R29LIVE"), [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version="r29")
    store.transfer_claim_owner("r25", A, live)
    store._write("UPDATE launch_claims SET status = 'pending', campaign_id = '' WHERE version_id = ?", ("r25",))
    jobs = app.extensions["adflow"]["jobs"]
    notes, _live = jobs.runner._disable_marked(
        api, A, _bodies(camp, group, ad, "ENABLE"),
        {"campaign_id": "", "adgroup_id": "", "ad_ids": []},
        disable_all=True,
        guard=jobs._skip_live_claim("r25", A),
    )
    assert _names(api)[0]["operation_status"] == "ENABLE"
    assert not any(camp["campaign_id"] in note for note in notes)


def test_a_disable_that_hits_a_live_claim_is_restored_in_the_same_tick(app, monkeypatch):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    store.set_setting(f"job_cancel:{job['id']}", "1")
    store.update_job_status(job["id"], "cancelled")
    store._write("UPDATE launch_claims SET campaign_id = '' WHERE version_id = ?", ("r25",))
    store.schedule_late_reconcile(
        "r25", A, job["id"], 0, "manual", _bodies(camp, group, ad),
        {"campaign_id": "", "adgroup_id": "", "ad_ids": []},
        False, 60,
    )
    live = store.create_job("R29BACK", _spec("R29BACK"), [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version="r29b")
    original = app.extensions["adflow"]["jobs"].runner._disable_one

    def claim_then_disable(api_client, advertiser_id, kind, object_id, mode):
        if kind == "campaign" and object_id == camp["campaign_id"]:
            store.transfer_claim_owner("r25", A, live)
            store._write(
                "UPDATE launch_claims SET status = 'pending', campaign_id = ? WHERE version_id = ?",
                (camp["campaign_id"], "r25"),
            )
        return original(api_client, advertiser_id, kind, object_id, mode)

    monkeypatch.setattr(app.extensions["adflow"]["jobs"].runner, "_disable_one", claim_then_disable)
    store._write("UPDATE late_reconcile SET next_at = '' WHERE version_id = ?", ("r25",))
    app.extensions["adflow"]["jobs"].reconcile_late()
    assert _names(api)[0]["operation_status"] == "ENABLE"
    assert not any(camp["campaign_id"] in row["detail"] for row in store.recent_audit(20) if row["action"] == "late_duplicate_disabled")
