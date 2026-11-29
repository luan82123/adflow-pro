"""29/11/2026 (test trực tiếp trên app): «Tạo thật» bị từ chối «Đánh dấu xác nhận lần 2» nhưng không có ô nào để xác nhận.

Ngân sách thấp hơn mức tối thiểu đã cấu hình (mặc định chiến dịch 500.000 VND) là cảnh báo cần xác nhận lần 2.
Các test cũ gửi thẳng guard_confirm=1 nên không phát hiện trang thiếu ô. Test này đi đúng đường của người dùng.
"""

import re
import time

import builder
from tests.test_qa_r18 import _csrf
from tests.test_taothat_rc import _form

A = "7200000000000002001"


def _template(store):
    form = _form(budget_level="campaign", budget_VND="300000", identity_mode="custom", custom_display_name="AdFlow", video_id="vid-1")
    return store.save_template("Mẫu ngân sách thấp", builder.form_to_template(form).as_dict())


def _flashes(client):
    with client.session_transaction() as sess:
        return [m for _, m in sess.pop("_flashes", [])]


def _dry_run_job(client, store):
    tid = _template(store)
    token = _csrf(client, "/accounts")
    html = client.post("/bulk_mapping", data={"csrf": token, "template_id": str(tid), "ids": [A]}).get_data(as_text=True)
    resp = client.post("/bulk", data={"csrf": token, "action": "dry_run", "adv": A, f"include_{A}": "1", "job_name": "T"})
    jid = int(resp.headers["Location"].rstrip("/").split("/")[-1])
    _wait(store, jid)
    return token, html, jid


def _wait(store, jid):
    for _ in range(100):
        job = store.get_job(jid)
        if job["status"] not in ("queued", "running"):
            assert any(item["status"] == "success" for item in job["items"]), job["items"]
            return job
        time.sleep(0.05)
    raise AssertionError("job kiểm tra không xong")


def test_mapping_page_offers_second_confirmation_when_guard_warns(client, app):
    store = app.extensions["adflow"]["store"]
    _, html, _ = _dry_run_job(client, store)
    assert "xác nhận lần 2" in html
    assert re.search(r'<input[^>]+name="guard_confirm"[^>]+value="1"', html)


def test_job_page_shows_guard_warning_and_confirm_box(client, app):
    store = app.extensions["adflow"]["store"]
    _, _, jid = _dry_run_job(client, store)
    html = client.get(f"/jobs/{jid}").get_data(as_text=True)
    assert 'id="guard-confirm"' in html
    assert "data-guard" in html and "guardOk(this)" in html
    assert "thấp hơn mức tối thiểu" in html


def test_run_real_from_job_page_works_once_confirmed(client, app):
    store = app.extensions["adflow"]["store"]
    token, _, jid = _dry_run_job(client, store)
    client.post(f"/jobs/{jid}/run-real", data={"csrf": token})
    assert any("xác nhận lần 2" in m for m in _flashes(client))
    resp = client.post(f"/jobs/{jid}/run-real", data={"csrf": token, "guard_confirm": "1"})
    assert resp.status_code == 302
    assert not any("xác nhận lần 2" in m for m in _flashes(client))


def test_job_page_without_guard_warning_has_no_confirm_box(client, app):
    store = app.extensions["adflow"]["store"]
    form = _form(identity_mode="custom", custom_display_name="AdFlow", video_id="vid-1")  # 200.000 VND cấp nhóm = đúng mức tối thiểu
    tid = store.save_template("Mẫu đủ ngân sách", builder.form_to_template(form).as_dict())
    token = _csrf(client, "/accounts")
    client.post("/bulk_mapping", data={"csrf": token, "template_id": str(tid), "ids": [A]})
    resp = client.post("/bulk", data={"csrf": token, "action": "dry_run", "adv": A, f"include_{A}": "1", "job_name": "T"})
    jid = int(resp.headers["Location"].rstrip("/").split("/")[-1])
    _wait(store, jid)
    html = client.get(f"/jobs/{jid}").get_data(as_text=True)
    assert 'id="guard-confirm"' not in html


# ---------- cũng tìm thấy khi test trực tiếp 29/11 ----------

def test_redact_keeps_the_word_access_token_but_hides_the_value():
    from redact import redact

    assert redact("Access-Token không hợp lệ") == "Access-Token không hợp lệ"
    assert "abc123" not in redact("x?access_token=abc123&y=1")
    assert "zzz999" not in redact('{"access_token": "zzz999"}')
    assert "qwe987" not in redact("Access-Token: qwe987")


def test_mock_reconnects_when_saved_token_is_stale_after_restart(app):
    import app as app_module
    from tiktok_api import TikTokAPI

    store = app.extensions["adflow"]["store"]
    config = app.extensions["adflow"]["config"]
    store.save_token("token-cua-lan-chay-truoc", ["7200000000000002001"])
    app_module.seed_mock_connection(app)
    token = store.read_token()
    assert token != "token-cua-lan-chay-truoc"
    TikTokAPI(config.api_base, token, mode=config.mode).bc_get(1, 1)  # không ném 40105


def test_local_machine_times_are_not_shifted_another_seven_hours(monkeypatch):
    """Máy Windows đặt giờ Việt Nam: expires_at / created_at lưu theo giờ máy, không được cộng 7 tiếng nữa."""
    import os
    import time as _time

    import bulkedit

    monkeypatch.setenv("TZ", "Asia/Ho_Chi_Minh")
    if hasattr(_time, "tzset"):
        _time.tzset()
    try:
        assert bulkedit.vn_text("2026-11-29 16:34:00", local=True) == "16:34 29/11/2026"
        assert bulkedit.vn_text("2026-11-29 09:34:00") == "16:34 29/11/2026"  # chuỗi UTC vẫn đổi như cũ
    finally:
        monkeypatch.delenv("TZ", raising=False)
        if hasattr(_time, "tzset"):
            _time.tzset()
    assert os.environ.get("TZ") is None
