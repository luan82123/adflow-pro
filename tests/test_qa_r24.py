"""QA R24: request tới sau late_until, XMP hợp lệ, và xoá file."""

import os
import threading
import time

from tests.test_qa_r18 import MP4, _box, _csrf, _spec
from tiktok_api import TikTokAPI, TikTokError, late_margin, request_timeout

A = "7200000000000002001"


def _api(app, store):
    return TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())


def _named(api, advertiser, name):
    return [row for row in (api.campaign_get(advertiser).get("list") or []) if name in str(row.get("campaign_name") or "")]


def test_object_arriving_after_late_until_is_disabled(app, monkeypatch):
    monkeypatch.setenv("ADFLOW_REQUEST_TIMEOUT", "1")
    monkeypatch.setenv("ADFLOW_LATE_MARGIN", "0.15")
    monkeypatch.setenv("ADFLOW_MOCK_DEDUPE", "0")
    monkeypatch.setenv("ADFLOW_LATE_SWEEP_INTERVAL", "0.1")
    monkeypatch.setenv("ADFLOW_LATE_RECONCILE_FOR", "5")
    store = app.extensions["adflow"]["store"]
    jobs = app.extensions["adflow"]["jobs"]
    original = TikTokAPI.campaign_create
    sent = []

    def first_lands_late(self, body):
        sent.append(body.get("operation_status"))
        if len(sent) == 1 and "R24LATE" in str(body.get("campaign_name") or ""):
            def land():
                time.sleep(1.6)
                original(self, body)
            threading.Thread(target=land, daemon=True).start()
            raise TikTokError("timeout", ambiguous=True)
        return original(self, body)

    monkeypatch.setattr(TikTokAPI, "campaign_create", first_lands_late)
    job_id = store.create_job(
        "R24LATE",
        _spec("R24LATE"),
        [{"advertiser_id": A, "overrides": {"_item_index": 0}}],
        dry_run=False,
        launch_version="r24-late",
    )
    jobs.run_inline(job_id, confirmed=True)
    assert "DISABLE" in sent
    time.sleep(0.8)
    jobs.reconcile_late()
    camps = _named(_api(app, store), A, "R24LATE")
    enabled = [row for row in camps if str(row.get("operation_status") or "").upper() == "ENABLE"]
    assert len(camps) == 2
    assert len(enabled) == 1
    assert any(row["action"] == "late_duplicate_disabled" for row in store.recent_audit(20))


def test_cancelled_job_disables_an_object_that_lands_after_the_window(app, monkeypatch):
    monkeypatch.setenv("ADFLOW_REQUEST_TIMEOUT", "1")
    monkeypatch.setenv("ADFLOW_LATE_MARGIN", "0.15")
    monkeypatch.setenv("ADFLOW_MOCK_DEDUPE", "0")
    monkeypatch.setenv("ADFLOW_LATE_RECONCILE_FOR", "5")
    store = app.extensions["adflow"]["store"]
    jobs = app.extensions["adflow"]["jobs"]
    original = TikTokAPI.campaign_create

    def first_lands_late(self, body):
        if "R24STOP" in str(body.get("campaign_name") or ""):
            store.set_setting(f"job_cancel:{job_id}", "1")
            def land():
                time.sleep(1.6)
                original(self, body)
            threading.Thread(target=land, daemon=True).start()
            raise TikTokError("timeout", ambiguous=True)
        return original(self, body)

    monkeypatch.setattr(TikTokAPI, "campaign_create", first_lands_late)
    job_id = store.create_job(
        "R24STOP",
        _spec("R24STOP"),
        [{"advertiser_id": A, "overrides": {"_item_index": 0}}],
        dry_run=False,
        launch_version="r24-stop",
    )
    jobs.run_inline(job_id, confirmed=True)
    time.sleep(0.8)
    store._write("UPDATE late_reconcile SET next_at = ''")
    jobs.reconcile_late()
    camps = _named(_api(app, store), A, "R24STOP")
    assert camps
    assert all(str(row.get("operation_status") or "").upper() == "DISABLE" for row in camps)
    assert store.get_job(job_id)["status"] == "cancelled"


def test_xmp_and_titles_pass_but_short_polyglots_do_not():
    from app import _magic_ok

    xmp = (
        b'<?xpacket begin="?" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        b'<rdf:Description rdf:about=""/></rdf:RDF></x:xmpmeta><?xpacket end="w"?>'
    )
    app1 = b"http://ns.adobe.com/xap/1.0/\x00" + xmp
    jpeg = b"\xff\xd8\xff\xe1" + (2 + len(app1)).to_bytes(2, "big") + app1 + b"\xff\xd9"
    assert _magic_ok("xmp.jpg", jpeg)
    comment = b"<Optimized by JPEGmini 3.0>"
    com = b"\xff\xd8\xff\xfe" + (2 + len(comment)).to_bytes(2, "big") + comment + b"\xff\xd9"
    assert _magic_ok("mini.jpg", com)
    base = _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + _box(b"mdat", b"\x00" * 8)
    assert _magic_ok("xmp.mp4", base[:20] + _box(b"uuid", xmp) + base[20:])
    assert _magic_ok("title.mp4", _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42") + _box(b"free", b"Promo <Summer> 2027") + _box(b"mdat", b"\x00" * 8))
    assert _magic_ok("rand.mp4", base + _box(b"free", os.urandom(4096)))
    assert not _magic_ok("embed.mp4", base + _box(b"free", os.urandom(4) + b"<embed src=//e>" + os.urandom(4)))
    assert not _magic_ok("form.mp4", base + _box(b"free", b"\x00\xff" + b"<form action=x>" + b"\x00\xff"))
    assert not _magic_ok("base.mp4", base + _box(b"free", b"\x01" + b"<base href=//x>" + b"\x02"))
    assert not _magic_ok("focus.mp4", base + _box(b"free", b"\x00" + b"<x onfocus=a>" + b"\x00"))
    assert not _magic_ok("script-xmp.jpg", b"\xff\xd8\xff\xfe" + (2 + len(b"<script>alert(1)</script>")).to_bytes(2, "big") + b"<script>alert(1)</script>" + b"\xff\xd9")


def test_png_text_metadata_is_allowed():
    import zlib
    from app import _magic_ok

    def chunk(kind, data):
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return len(data).to_bytes(4, "big") + kind + data + crc.to_bytes(4, "big")

    ihdr = b"\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00"
    text = b"Software\x00Canva <https://www.canva.com>"
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"tEXt", text) + chunk(b"IEND", b"")
    assert _magic_ok("canva.png", png)
    xmp = b"XML:com.adobe.xmp\x00" + b'<x:xmpmeta xmlns:x="adobe:ns:meta/"></x:xmpmeta>'
    itxt = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"iTXt", xmp) + chunk(b"IEND", b"")
    assert _magic_ok("xmp.png", itxt)


def test_timeout_floor_and_late_margin(monkeypatch):
    monkeypatch.setenv("ADFLOW_REQUEST_TIMEOUT", "0.001")
    assert request_timeout() == 1
    monkeypatch.setenv("ADFLOW_REQUEST_TIMEOUT", "12")
    assert request_timeout() == 12
    monkeypatch.setenv("ADFLOW_LATE_MARGIN", "nan")
    assert late_margin() == 5
    monkeypatch.setenv("ADFLOW_LATE_MARGIN", "-3")
    assert late_margin() == 5
    monkeypatch.setenv("ADFLOW_LATE_MARGIN", "2")
    assert late_margin() == 2


def test_raw_video_id_blocks_delete_and_finished_jobs_do_not_leak_names(client, app):
    store = app.extensions["adflow"]["store"]
    token = _csrf(client)
    client.post("/creatives/upload", data={"csrf": token, "file": (__import__("io").BytesIO(MP4), "clip.mp4")}, follow_redirects=True)
    row = store.list_media()[0]
    store._write("UPDATE media SET video_id = ? WHERE id = ?", ("vid-clip", row["id"]))
    store.save_template("Mau Bi Mat", {"ad": {"video_id": "vid-clip"}})
    blocked = client.post(f"/media/{row['id']}/delete", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    text = blocked.get_data(as_text=True)
    assert "một mẫu" in text
    assert "Mau Bi Mat" not in text
    assert store.get_media(row["id"])
    store._write("DELETE FROM templates")
    store.save_template("Xong", {"videos": [str(row["id"])], "ad": {"media_id": str(row["id"])}})
    store._write("DELETE FROM templates")
    spec = {"videos": [str(row["id"])], "ad": {"media_id": str(row["id"])}}
    job_id = store.create_job("R24DONE", spec, [{"advertiser_id": A, "overrides": {}}], dry_run=True)
    store.update_job_status(job_id, "success")
    gone = client.post(f"/media/{row['id']}/delete", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    assert "Đã xoá" in gone.get_data(as_text=True)
    assert store.get_media(row["id"]) is None


def test_succeeded_item_finalizes_a_pending_claim(app):
    store = app.extensions["adflow"]["store"]
    job_id = store.create_job("R24FIN", _spec("R24FIN"), [{"advertiser_id": A, "overrides": {"_item_index": 0}}], dry_run=False, launch_version="r24-fin")
    app.extensions["adflow"]["jobs"].run_inline(job_id, confirmed=True)
    assert store.get_job(job_id)["status"] == "success"
    store._write("UPDATE launch_claims SET status = 'pending' WHERE version_id = ?", ("r24-fin",))
    assert store.finalize_succeeded_claims() == 1
    assert store.get_launch_claim("r24-fin", A)["status"] == "created"
