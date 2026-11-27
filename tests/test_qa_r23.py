"""QA R23: không tạo thêm khi request timeout còn có thể tới TikTok."""

import os
import threading
import time

import pytest

import builder
from security import hash_password
from tests.test_qa_r18 import MP4, _box, _csrf, _spec
from tiktok_api import TikTokAPI, TikTokError, request_timeout

A = "7200000000000002001"
B = "7200000000000002002"


def _api(app, store):
    return TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())


def _rows(api, advertiser, name):
    return [row for row in (api.campaign_get(advertiser).get("list") or []) if name in str(row.get("campaign_name") or "")]


def test_timeout_recovery_waits_and_does_not_create_twice(app, monkeypatch):
    monkeypatch.setenv("ADFLOW_REQUEST_TIMEOUT", "0.25")
    monkeypatch.setenv("ADFLOW_LATE_MARGIN", "0.3")
    monkeypatch.setenv("ADFLOW_MOCK_DEDUPE", "0")
    store = app.extensions["adflow"]["store"]
    calls = []
    original = TikTokAPI.campaign_create

    def first_times_out(self, body):
        calls.append(body.get("campaign_name"))
        if len(calls) == 1 and "R23TO" in str(body.get("campaign_name") or ""):
            def land():
                time.sleep(0.3)
                original(self, body)
            threading.Thread(target=land, daemon=True).start()
            raise TikTokError("timeout", ambiguous=True)
        return original(self, body)

    monkeypatch.setattr(TikTokAPI, "campaign_create", first_times_out)
    job_id = store.create_job(
        "R23TO",
        _spec("R23TO"),
        [{"advertiser_id": A, "overrides": {"_item_index": 0}}],
        dry_run=False,
        launch_version="r23-to",
    )
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    job = store.get_job(job_id)
    assert job["status"] == "success", job["items"][0].get("error")
    assert len(calls) == 1
    assert len(_rows(_api(app, store), A, "R23TO")) == 1


def test_timeout_after_cancel_does_not_flip_the_job_to_success(app, monkeypatch):
    monkeypatch.setenv("ADFLOW_REQUEST_TIMEOUT", "0.2")
    monkeypatch.setenv("ADFLOW_LATE_MARGIN", "0.25")
    monkeypatch.setenv("ADFLOW_MOCK_DEDUPE", "0")
    store = app.extensions["adflow"]["store"]
    original = TikTokAPI.campaign_create

    def first_times_out(self, body):
        if "R23CANCEL" in str(body.get("campaign_name") or ""):
            store.set_setting("job_cancel:1", "1")
            def land():
                time.sleep(0.15)
                original(self, body)
            threading.Thread(target=land, daemon=True).start()
            raise TikTokError("timeout", ambiguous=True)
        return original(self, body)

    monkeypatch.setattr(TikTokAPI, "campaign_create", first_times_out)
    job_id = store.create_job(
        "R23CANCEL",
        _spec("R23CANCEL"),
        [{"advertiser_id": A, "overrides": {"_item_index": 0}}],
        dry_run=False,
        launch_version="r23-cancel",
    )
    # create_job id may not be 1 if the db is fresh it is. Set the flag for the real id inside the hook via a list.
    seen = {}

    def timed(self, body):
        if "R23CANCEL" in str(body.get("campaign_name") or "") and not seen.get("done"):
            seen["done"] = True
            store.set_setting(f"job_cancel:{job_id}", "1")
            def land():
                time.sleep(0.15)
                original(self, body)
            threading.Thread(target=land, daemon=True).start()
            raise TikTokError("timeout", ambiguous=True)
        return original(self, body)

    monkeypatch.setattr(TikTokAPI, "campaign_create", timed)
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    job = store.get_job(job_id)
    assert job["status"] == "cancelled", job
    camps = _rows(_api(app, store), A, "R23CANCEL")
    assert len(camps) <= 1
    if camps:
        assert camps[0]["operation_status"] == "DISABLE"


def test_foreign_pixel_is_not_sent(client, app):
    store = app.extensions["adflow"]["store"]
    pixels = store.list_pixels()
    hcm = next(row for row in pixels if "HCM" in (row.get("name") or ""))
    token = _csrf(client)
    spec = _spec("R23PIX")
    spec["campaign"]["objective_type"] = "WEB_CONVERSIONS"
    spec["adgroup"]["optimization_goal"] = "CONVERT"
    spec["adgroup"]["billing_event"] = "OCPM"
    spec["adgroup"]["optimization_event"] = "COMPLETE_PAYMENT"
    spec["adgroup"]["pixel_id"] = hcm["pixel_id"]
    store.save_wizard_draft("r23pix", spec, "R23PIX", "admin@adflow.local")
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = "r23pix"
        sess["csrf"] = token
    before = len(store.list_jobs())
    response = client.post(
        "/bulk",
        data={"csrf": token, "enabled": A, f"pixel_{A}": hcm["pixel_id"], "dry_run": "1"},
        follow_redirects=True,
    )
    html = response.get_data(as_text=True)
    assert "Pixel đã chọn không còn thuộc tài khoản này." in html
    assert hcm["pixel_id"] not in html or "không còn thuộc" in html
    assert len(store.list_jobs()) == before


def test_media_dedupe_is_per_owner_and_referenced_files_stay(client, app):
    store = app.extensions["adflow"]["store"]
    token = _csrf(client)
    staff = app.test_client()
    store.upsert_user("staff23@x.vn", hash_password("Staff@123"), "staff")
    staff_token = _csrf(staff, "/login")
    staff.post("/login", data={"csrf": staff_token, "email": "staff23@x.vn", "password": "Staff@123"})
    staff_token = _csrf(staff, "/creatives")
    staff.post("/creatives/upload", data={"csrf": staff_token, "file": ( __import__("io").BytesIO(MP4), "same.mp4")}, follow_redirects=False)
    admin = client.post("/creatives/upload", data={"csrf": token, "file": (__import__("io").BytesIO(MP4), "same.mp4")}, follow_redirects=True)
    assert "đã có trong thư viện" not in admin.get_data(as_text=True)
    rows = store.list_media()
    assert len(rows) == 2
    assert {row["owner_email"] for row in rows} == {"staff23@x.vn", "admin@adflow.local"}
    admin_row = next(row for row in rows if row["owner_email"] == "admin@adflow.local")
    store.save_template("Đang dùng", {"videos": [str(admin_row["id"])], "ad": {"media_id": str(admin_row["id"])}})
    kept = client.post(f"/media/{admin_row['id']}/delete", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert "đang được" in kept.get_data(as_text=True).lower() or "Chưa xoá" in kept.get_data(as_text=True)
    assert store.get_media(admin_row["id"])


def test_binary_free_box_is_accepted_and_text_polyglot_is_not():
    from app import _magic_ok

    base = _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + _box(b"mdat", b"\x00" * 16)
    assert _magic_ok("rand.mp4", base + _box(b"free", os.urandom(4096)))
    assert _magic_ok("ok.mp4", base)
    assert not _magic_ok("embed.mp4", base + _box(b"uuid", b"<embed src=javascript:alert(1)>" + b"\x00" * 8))
    assert not _magic_ok("focus.mp4", base + _box(b"meta", b"onfocus=alert(1) x"))
    jpeg = b"\xff\xd8\xff\xfe" + (2 + len(b"<form action=javascript:x>")).to_bytes(2, "big") + b"<form action=javascript:x>" + b"\xff\xd9"
    assert not _magic_ok("form.jpg", jpeg)


def test_sweep_get_error_is_reported(app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    job_id = store.create_job("R23SW", _spec("R23SW"), [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version="r23-sw")
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    item = store.get_job(job_id)["items"][0]
    api = _api(app, store)

    def boom(self, advertiser_id):
        raise TikTokError("get down", code=500)

    monkeypatch.setattr(TikTokAPI, "campaign_get", boom)
    monkeypatch.setattr(TikTokAPI, "smart_plus_campaign_get", boom)
    notes = app.extensions["adflow"]["jobs"].runner._sweep_extras(api, A, item["result"]["payloads"], item["result"]["created"])
    assert notes and "Không quét được" in notes[0]
    assert any(row["action"] == "sweep_failed" for row in store.recent_audit(10))


def test_request_timeout_rejects_bad_values(monkeypatch):
    monkeypatch.setenv("ADFLOW_REQUEST_TIMEOUT", "0")
    assert request_timeout() == 30
    monkeypatch.setenv("ADFLOW_REQUEST_TIMEOUT", "-5")
    assert request_timeout() == 30
    monkeypatch.setenv("ADFLOW_REQUEST_TIMEOUT", "nan")
    assert request_timeout() == 30
    monkeypatch.setenv("ADFLOW_REQUEST_TIMEOUT", "12")
    assert request_timeout() == 12
