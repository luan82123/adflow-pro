"""QL-28 phần A: sự kiện tối ưu theo pixel + chuyển đổi tùy chỉnh (một pixel). Không đụng tiền."""

import time

import pytest

import builder
import mock_tiktok
import pixelevents
from tests.test_qa_r18 import _csrf
from tests.test_taothat_rc import _form, _job_from, _open_mapping, _start
from tiktok_api import TikTokAPI, TikTokError

HN = "7200000000000002001"
PX = "7300000000000003001"


def _store_api(app):
    store = app.extensions["adflow"]["store"]
    config = app.extensions["adflow"]["config"]
    return store, TikTokAPI(config.api_base, store.read_token(), mode="mock")


def test_statuses_from_stats_and_custom_conversions(app):
    store, api = _store_api(app)
    data = pixelevents.load(store, api, HN, PX)
    std = {row["code"]: row["status"] for row in data["standard"]}
    assert std == {"COMPLETE_PAYMENT": "ACTIVE", "ADD_TO_CART": "NO_RECENT_ACTIVITY", "ON_WEB_DETAIL": "WAITING_FOR_ACTIVITY"}
    cc = {row["custom_conversion_id"]: row["status"] for row in data["custom"]}
    assert cc == {"CC_ACTIVE_1": "ACTIVE", "CC_QUIET_1": "NO_RECENT_ACTIVITY", "CC_WAIT_1": "WAITING_FOR_ACTIVITY"}
    assert not data["warnings"]


def test_annotate_greys_out_with_reasons(app):
    store, api = _store_api(app)
    data = pixelevents.annotate(pixelevents.load(store, api, HN, PX), "WEB_CONVERSIONS", "CONVERT")
    cc = {row["custom_conversion_id"]: row for row in data["custom"]}
    assert cc["CC_ACTIVE_1"]["allowed"] and cc["CC_QUIET_1"]["allowed"]
    assert not cc["CC_WAIT_1"]["allowed"] and cc["CC_WAIT_1"]["reason"]
    click = pixelevents.annotate(pixelevents.load(store, api, HN, PX), "WEB_CONVERSIONS", "CLICK")
    assert not any(row["allowed"] for row in click["custom"])


def test_standard_tab_lists_only_optimizable_events_active_first_with_am_names():
    payload = {"standard": [
        {"code": "", "event_type": "PAGE_VIEW", "name": "PageView", "optimizable": False, "deprecated": False, "status": "ACTIVE"},
        {"code": "", "event_type": "registerSubmit", "name": "registerSubmit", "optimizable": False, "deprecated": False, "status": "WAITING_FOR_ACTIVITY"},
        {"code": "ON_WEB_CART", "event_type": "ON_WEB_CART", "name": "x", "optimizable": True, "deprecated": False, "status": "WAITING_FOR_ACTIVITY"},
        {"code": "ON_WEB_DETAIL", "event_type": "ON_WEB_DETAIL", "name": "x", "optimizable": True, "deprecated": False, "status": "ACTIVE"},
    ], "custom": []}
    rows = pixelevents.annotate(payload, "WEB_CONVERSIONS", "CONVERT")["standard"]
    labels = [r["label"] for r in rows]
    assert labels[0] == "Xem nội dung" and rows[0]["status"] == "ACTIVE"
    assert "Thêm vào giỏ hàng" in labels
    assert not {"PageView", "registerSubmit"} & set(labels)
    assert len(labels) == len(set(labels))


def test_missing_scopes_degrade_gracefully_and_are_not_cached(app, monkeypatch):
    store, api = _store_api(app)
    monkeypatch.setenv("ADFLOW_MOCK_PIXEL_STATS_FAIL", "1")
    monkeypatch.setenv("ADFLOW_MOCK_CC_FAIL", "1")
    data = pixelevents.load(store, api, HN, PX)
    assert len(data["warnings"]) == 1 and data["cc_warning"]
    assert data["standard"] and all(row["status"] == "UNKNOWN" for row in data["standard"])
    assert data["custom"] == []
    assert store.get_pixel_events(HN, PX) is None


def test_cache_and_refresh(app, monkeypatch):
    store, api = _store_api(app)
    pixelevents.load(store, api, HN, PX)
    calls = []
    real = TikTokAPI._request

    def spy(self, method, path, **kw):
        calls.append(path)
        return real(self, method, path, **kw)

    monkeypatch.setattr(TikTokAPI, "_request", spy)
    assert pixelevents.load(store, api, HN, PX)["cached"] and not calls
    pixelevents.load(store, api, HN, PX, refresh=True)
    assert "/pixel/list/" in calls and "/custom_conversion/list/" in calls


def test_pixel_list_reads_every_page(app):
    store, api = _store_api(app)
    with mock_tiktok._lock:
        for i in range(25):
            mock_tiktok.STATE["pixels"].append({"pixel_id": f"79000000000000{i:05d}", "pixel_code": f"P{i}", "pixel_name": f"Pixel {i}", "bc_id": "", "advertiser_id": "7200000000000002099", "events": []})
    data = api.pixel_list("7200000000000002099")
    assert len(data["pixels"]) == 25
    one = api.pixel_list("7200000000000002099", pixel_id="7900000000000000024")
    assert [row["pixel_id"] for row in one["pixels"]] == ["7900000000000000024"]


def test_events_api_route(client, app):
    resp = client.get(f"/api/pixels/{HN}/{PX}/events?objective=WEB_CONVERSIONS&goal=CONVERT")
    data = resp.get_json()
    assert resp.status_code == 200 and data["ok"] and data["custom"] and "90 ngày" in data["note"]
    assert client.get(f"/api/pixels/{HN}/7300000000000003002/events").status_code == 404


def test_template_page_has_event_panel(client):
    page = client.get("/campaigns/new").get_data(as_text=True)
    assert 'id="px-events"' in page and 'name="custom_conversion_id"' in page


# ---------------- builder ----------------

def _spec(**extra):
    data = builder.form_to_template(_form(pixel_id=PX, optimization_goal="CONVERT", **extra))
    return builder.template_to_spec(data)


def test_custom_conversion_payload_only_with_convert_and_pixel():
    spec = _spec(custom_conversion_id="CC_ACTIVE_1", optimization_event="COMPLETE_PAYMENT")
    assert spec["adgroup"]["custom_conversion_id"] == "CC_ACTIVE_1"
    body = builder.payloads(HN, spec)["adgroup"]
    assert body.get("custom_conversion_id") == "CC_ACTIVE_1" and body.get("optimization_event") == "COMPLETE_PAYMENT"


def test_custom_conversion_rejected_for_per_account_pixels():
    spec = _spec(custom_conversion_id="CC_ACTIVE_1", pixel_mode="per_account")
    assert any("một pixel chung" in err for err in builder.validate(spec))


def test_custom_conversion_rejected_without_convert_goal():
    spec = _spec(custom_conversion_id="CC_ACTIVE_1")
    spec["adgroup"]["optimization_goal"] = "CLICK"
    assert any("mục đích tối ưu Chuyển đổi" in err for err in builder.validate(spec))


# ---------------- kiểm lại lúc gửi ----------------

@pytest.mark.parametrize(
    "cc,event,ok",
    [
        ("CC_ACTIVE_1", "COMPLETE_PAYMENT", True),
        ("CC_QUIET_1", "ADD_TO_CART", True),
        ("CC_WAIT_1", "ON_WEB_DETAIL", False),
        ("CC_ACTIVE_1", "ADD_TO_CART", False),
        ("CC_MISSING", "COMPLETE_PAYMENT", False),
    ],
)
def test_launch_recheck(app, cc, event, ok):
    store, api = _store_api(app)
    assert (pixelevents.check_custom_conversion(api, HN, PX, cc, event) == "") is ok


def test_launch_recheck_fails_closed_on_api_error():
    class Broken:
        def custom_conversion_list(self, adv, pixel):
            raise TikTokError("down")

    assert "Không tạo" in pixelevents.check_custom_conversion(Broken(), HN, PX, "CC_ACTIVE_1", "COMPLETE_PAYMENT")


def _run_real(client, app, **template):
    store = app.extensions["adflow"]["store"]
    store.save_video_binding("v1", HN, "v1")
    tid = store.save_template("Mẫu CC", builder.form_to_template(_form(pixel_id=PX, optimization_goal="CONVERT", **template)).as_dict())
    token, _ = _open_mapping(client, store, tid, [HN])
    job = _job_from(_start(client, token, HN), store)
    deadline = time.time() + 8
    while time.time() < deadline:
        fresh = store.get_job(job["id"])
        if fresh and fresh["status"] in ("success", "failed", "partial"):
            job = fresh
            break
        time.sleep(0.05)
    sent = []
    original = TikTokAPI.adgroup_create

    def group(self, body):
        sent.append(body)
        return original(self, body)

    TikTokAPI.adgroup_create = group
    try:
        before = {row["id"] for row in store.list_jobs()}
        page = client.post(f"/jobs/{job['id']}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
        # Chạy thật tạo job mới chạy nền: chờ nó xong trong lúc vẫn còn bắt adgroup_create.
        deadline = time.time() + 10
        while time.time() < deadline:
            new = [row for row in store.list_jobs() if row["id"] not in before]
            if not new or all(store.get_job(row["id"])["status"] in ("success", "failed", "partial", "blocked", "cancelled") for row in new):
                break
            time.sleep(0.05)
    finally:
        TikTokAPI.adgroup_create = original
    return job, page.get_data(as_text=True), sent


def test_run_real_sends_an_eligible_custom_conversion(client, app):
    job, html, sent = _run_real(client, app, custom_conversion_id="CC_ACTIVE_1", optimization_event="COMPLETE_PAYMENT")
    assert job["status"] == "success", (job.get("items") or [{}])[0].get("error")
    assert sent and sent[0].get("custom_conversion_id") == "CC_ACTIVE_1"


def test_run_real_blocks_a_custom_conversion_that_went_inactive(client, app):
    with mock_tiktok._lock:
        for row in mock_tiktok.STATE["custom_conversions"]:
            if row["custom_conversion_id"] == "CC_QUIET_1":
                row["activity_info"] = {"activity_status": "ACTIVE"}
    job, _, _ = _run_real(client, app, custom_conversion_id="CC_QUIET_1", optimization_event="ADD_TO_CART")
    assert job["status"] == "success", (job.get("items") or [{}])[0].get("error")
    with mock_tiktok._lock:
        for row in mock_tiktok.STATE["custom_conversions"]:
            if row["custom_conversion_id"] == "CC_QUIET_1":
                row["activity_info"] = {"activity_status": "WAITING_FOR_ACTIVITY"}
    store = app.extensions["adflow"]["store"]
    # job đã có ở trên; chạy thật lần nữa trên job mới với CC giờ đã không hợp lệ
    job2, html, sent = _run_real(client, app, custom_conversion_id="CC_QUIET_1", optimization_event="ADD_TO_CART")
    assert job2["status"] == "success", "dry-run vẫn đạt (dry-run không đọc CC)"
    assert sent == []
    latest = store.get_job(max(row["id"] for row in store.list_jobs()))
    errors = " ".join(str(item.get("error") or "") for item in (latest.get("items") or []))
    assert "Chuyển đổi tùy chỉnh" in errors + html, (errors, latest["status"])


class _FakeApi:
    def __init__(self, stats):
        self.stats = stats

    def pixel_list(self, adv, pixel_id=""):
        return {"pixels": [{"pixel_id": PX, "events": [
            {"optimization_event": "ON_WEB_DETAIL", "event_type": "ON_WEB_DETAIL", "event_code": "ViewContent", "name": "Xem nội dung"},
            {"optimization_event": "SHOPPING", "event_type": "SHOPPING", "event_code": "CompletePayment", "name": "Mua hàng"},
        ]}]}

    def pixel_event_stats(self, adv, ids, start, end):
        return {"statistics": self.stats}

    def custom_conversion_list(self, adv, pixel):
        return {"custom_conversions": []}


def test_stats_match_by_event_code_style_names():
    rows = [{"pixel_id": PX, "event_type": "ViewContent", "total_count": 9}, {"pixel_id": PX, "pixel_event_type": "complete_payment", "total_count": "3"}]
    data = pixelevents._fresh(HN, PX, _FakeApi(rows))
    status = {row["code"]: row["status"] for row in data["standard"]}
    assert status == {"ON_WEB_DETAIL": "ACTIVE", "SHOPPING": "ACTIVE"}


def test_empty_stats_means_unknown_not_waiting():
    data = pixelevents._fresh(HN, PX, _FakeApi([]))
    assert all(row["status"] == "UNKNOWN" for row in data["standard"])
    assert any("không trả số liệu" in w for w in data["warnings"])


def test_real_tiktok_nested_stats_shape():
    """Hình dạng TikTok thật trả (đọc từ Live 27/11): statistics lồng theo pixel."""
    nested = [{"statistics": [
        {"pixel_event_type": "ON_WEB_DETAIL", "total_count": 5893, "browser_event_total_count": 5888},
        {"pixel_event_type": "SHOPPING", "total_count": 662},
        {"custom_event_type": "login", "total_count": 6027},
    ]}]
    data = pixelevents._fresh(HN, PX, _FakeApi(nested))
    status = {row["code"]: row["status"] for row in data["standard"]}
    assert status == {"ON_WEB_DETAIL": "ACTIVE", "SHOPPING": "ACTIVE"}


def test_unfired_standard_events_are_listed_grey_like_ads_manager():
    rows = pixelevents.annotate(pixelevents._fresh(HN, PX, _FakeApi([{"statistics": [{"pixel_event_type": "ON_WEB_DETAIL", "total_count": 3}]}])), "WEB_CONVERSIONS", "CONVERT")["standard"]
    labels = [r["label"] for r in rows]
    assert labels[0] == "Xem nội dung" and rows[0]["status"] == "ACTIVE"
    assert "Thêm vào giỏ hàng" in labels and "Đặt hàng" in labels
    assert all(r["status"] != "ACTIVE" for r in rows[1:])
