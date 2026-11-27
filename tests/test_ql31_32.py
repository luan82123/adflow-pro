"""QL-31 (đọc lại nhanh, chạy nền, giới hạn chung) + QL-32 (lọc trạng thái TK). Chỉ đọc."""

import re
import threading
import time

import pytest

import accstatus
import readjob
import tiktok_api
from tiktok_api import TikTokAPI, TikTokError, _AppRateLimiter, app_limits

USD = "7200000000000002010"
VND = "7200000000000002006"
HN1 = "7200000000000002001"
HN2 = "7200000000000002002"
LIMITED = "7200000000000002005"


def _store_api(app):
    store = app.extensions["adflow"]["store"]
    return store, TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token())


def _csrf(client, path="/campaigns"):
    html = client.get(path).get_data(as_text=True)
    match = re.search(r'name="csrf" value="([^"]+)"', html)
    assert match
    # Mở trang Chiến dịch tự đọc nền các TK chưa có dữ liệu; chờ xong để test đếm request sạch.
    job = re.search(r'data-job-id="([0-9a-f]+)"', html)
    if job:
        readjob.wait_for(job.group(1), 30)
    return match.group(1)


# ---------------- bộ giới hạn chung ----------------

def test_app_limits_live_default_and_mock_off(monkeypatch):
    monkeypatch.delenv("ADFLOW_APP_QPS", raising=False)
    monkeypatch.delenv("ADFLOW_APP_QPM", raising=False)
    assert app_limits("live") == (8.0, 500.0)
    assert app_limits("mock") == (0.0, 0.0)
    monkeypatch.setenv("ADFLOW_APP_QPS", "4")
    monkeypatch.setenv("ADFLOW_APP_QPM", "nan")
    assert app_limits("live") == (4.0, 500.0)


def test_limiter_keeps_one_slot_for_writes_each_second():
    limiter = _AppRateLimiter()
    for _ in range(3):
        limiter.acquire(4, 0)
    started = time.monotonic()
    limiter.acquire(4, 0, priority=True)
    assert time.monotonic() - started < 0.2, "ghi phải dùng được chỗ chừa lại, không chờ"


def test_write_is_not_queued_behind_waiting_reads():
    limiter = _AppRateLimiter()
    limiter.acquire(2, 0)  # đọc dùng hết phần của đọc (2 - 1 chừa lại)
    order = []

    def reader(i):
        limiter.acquire(2, 0)
        order.append(f"r{i}")

    threads = [threading.Thread(target=reader, args=(i,)) for i in range(3)]
    for item in threads:
        item.start()
    time.sleep(0.05)
    started = time.monotonic()
    limiter.acquire(2, 0, priority=True)
    order.append("w")
    waited = time.monotonic() - started
    for item in threads:
        item.join(5)
    assert waited < 0.3
    assert order.index("w") == 0, order


def test_limiter_qpm_window_blocks_reads_but_not_reserved_writes():
    limiter = _AppRateLimiter()
    for _ in range(80):
        limiter.acquire(0, 100)
    done = threading.Event()

    def reader():
        limiter.acquire(0, 100)
        done.set()

    threading.Thread(target=reader, daemon=True).start()
    assert not done.wait(0.3), "đọc phải chờ khi đã dùng hết phần QPM của đọc"
    started = time.monotonic()
    limiter.acquire(0, 100, priority=True)
    assert time.monotonic() - started < 0.2


def test_request_uses_app_limiter_with_priority_for_writes(app, monkeypatch):
    store, api = _store_api(app)
    seen = []
    monkeypatch.setattr(tiktok_api._app_limiter, "acquire", lambda qps, qpm, priority=False, sleep=None: seen.append(priority) or 0.0)
    api.campaign_get(USD)
    assert seen and seen[-1] is False


# ---------------- đọc gọn ----------------

def test_list_slim_sends_fields_and_falls_back_on_40002(app, monkeypatch):
    _store, api = _store_api(app)
    calls = []
    real = TikTokAPI._paged

    def spy(self, path, advertiser_id, fields=None):
        calls.append(fields)
        if fields:
            raise TikTokError("Invalid fields", code=40002)
        return real(self, path, advertiser_id)

    monkeypatch.setattr(TikTokAPI, "_paged", spy)
    tiktok_api._SLIM_REFUSED.clear()
    data = api.list_slim("campaign", USD)
    assert "list" in data
    assert calls[0] == tiktok_api.LIST_FIELDS["campaign"] and calls[1] is None
    calls.clear()
    api.list_slim("campaign", USD)
    assert calls == [None], "đã biết TikTok từ chối fields thì không thử lại"
    tiktok_api._SLIM_REFUSED.clear()


def test_mock_accepts_the_slim_field_lists(app):
    _store, api = _store_api(app)
    tiktok_api._SLIM_REFUSED.clear()
    for level in ("campaign", "adgroup"):
        assert isinstance(api.list_slim(level, USD).get("list"), list)
    assert not tiktok_api._SLIM_REFUSED


# ---------------- job đọc song song ----------------

def test_parallel_read_is_faster_than_serial(app, monkeypatch):
    store, api = _store_api(app)
    monkeypatch.setenv("ADFLOW_MOCK_LATENCY_MS", "250")
    accounts = [row for row in store.list_accounts()][:6]
    started = time.monotonic()
    result = readjob.run(store, api, accounts, max_workers=4)
    elapsed = time.monotonic() - started
    serial = 6 * 2 * 0.25
    assert all(item["state"] == "ok" for item in result.values()), result
    assert elapsed < serial * 0.7, (elapsed, serial)


def test_failed_account_keeps_old_cache_and_is_named(client, app, monkeypatch):
    store, _api = _store_api(app)
    client.get(f"/campaigns?refresh=1&include_inactive=1")
    before = store.account_sync_meta("campaign")[HN1]["synced_at"]
    assert before
    store.replace_campaign_cache(HN1, "campaign", [{"object_id": "999", "name": "Bản lưu cũ", "status": "ENABLE", "budget": 1, "budget_mode": "BUDGET_MODE_DAY", "raw_json": "{}"}], before)
    monkeypatch.setenv("ADFLOW_MOCK_FAIL_ADV", HN1)
    page = client.get("/campaigns?refresh=1").get_data(as_text=True)
    assert "Bản lưu cũ" in page
    assert 'id="cm-stale-list"' in page
    assert "TKQC Hà Nội - Thời trang" in page[page.find('id="cm-stale-list"'):]
    assert store.account_sync_meta("campaign")[HN1]["synced_at"] == before
    assert [row["name"] for row in store.list_campaign_cache("campaign", HN1)] == ["Bản lưu cũ"]


def test_slow_account_times_out_without_holding_the_others(app, monkeypatch):
    store, api = _store_api(app)
    monkeypatch.setenv("ADFLOW_MOCK_SLOW_ADV", HN2)
    monkeypatch.setenv("ADFLOW_MOCK_SLOW_ADV_SECONDS", "4")
    accounts = [row for row in store.list_accounts() if row["advertiser_id"] in (HN1, HN2, VND)]
    started = time.monotonic()
    result = readjob.run(store, api, accounts, account_deadline=1, job_deadline=2.5, max_workers=3)
    assert time.monotonic() - started < 4
    assert result[HN1]["state"] == "ok" and result[VND]["state"] == "ok"
    assert result[HN2]["state"] == "timeout"


def test_inactive_accounts_are_skipped_by_default(app):
    store, _api = _store_api(app)
    store.update_account_status({HN2: "STATUS_DISABLE", VND: "STATUS_PENDING_CONFIRM"}, "2026-11-27 01:00:00")
    chosen, skipped = readjob.plan_accounts(store.list_accounts(), include_inactive=False)
    assert {row["advertiser_id"] for row in skipped} == {HN2, VND}
    assert LIMITED in {row["advertiser_id"] for row in chosen}, "Hạn chế vẫn đọc"
    chosen, skipped = readjob.plan_accounts(store.list_accounts(), include_inactive=True)
    assert not skipped


def test_refresh_job_route_reads_in_background_and_never_writes(client, app, monkeypatch):
    calls = []
    real = TikTokAPI._request

    def spy(self, method, path, **kw):
        calls.append((method, path))
        return real(self, method, path, **kw)

    monkeypatch.setattr(TikTokAPI, "_request", spy)
    token = _csrf(client)
    calls.clear()
    resp = client.post("/campaigns/refresh", data={"csrf": token, "level": "campaign"}, headers={"Accept": "application/json"})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    job_id = resp.get_json()["job_id"]
    readjob.wait_for(job_id, 30)
    status = client.get(f"/campaigns/refresh/{job_id}").get_json()
    assert status["state"] == "done" and status["done"] == status["total"] > 0
    assert calls and all(method == "GET" for method, _ in calls), calls
    assert all(path in ("/campaign/get/", "/adgroup/get/") for _, path in calls), calls
    page = client.get(f"/campaigns?job={job_id}").get_data(as_text=True)
    assert 'id="cm-job"' in page and "Đã đọc xong" in page


def test_refresh_scope_follows_the_account_filter(client, app):
    store, _api = _store_api(app)
    token = _csrf(client)
    resp = client.post("/campaigns/refresh", data={"csrf": token, "advertiser_id": USD}, headers={"Accept": "application/json"})
    job_id = resp.get_json()["job_id"]
    readjob.wait_for(job_id, 30)
    job = store.get_read_job(job_id)
    assert job["advertiser_ids"] == [USD]


def test_refresh_job_cancel(client, app, monkeypatch):
    store, _api = _store_api(app)
    monkeypatch.setenv("ADFLOW_MOCK_LATENCY_MS", "400")
    monkeypatch.setenv("ADFLOW_READ_WORKERS", "1")
    token = _csrf(client)
    job_id = client.post("/campaigns/refresh", data={"csrf": token, "include_inactive": "1"}, headers={"Accept": "application/json"}).get_json()["job_id"]
    client.post(f"/campaigns/refresh/{job_id}/cancel", data={"csrf": token}, headers={"Accept": "application/json"})
    readjob.wait_for(job_id, 30)
    job = store.get_read_job(job_id)
    assert job["state"] == "cancelled"
    assert any(value["state"] == "cancelled" for value in job["per_account"].values())


def test_get_refresh_does_not_reread_accounts_with_known_empty_lists(client, app, monkeypatch):
    calls = []
    real = TikTokAPI._request

    def spy(self, method, path, **kw):
        calls.append(path)
        return real(self, method, path, **kw)

    client.get("/campaigns?refresh=1&include_inactive=1")
    monkeypatch.setattr(TikTokAPI, "_request", spy)
    client.get("/campaigns")
    assert not [path for path in calls if path in ("/campaign/get/", "/adgroup/get/")], calls


# ---------------- QL-32 trạng thái ----------------

@pytest.mark.parametrize(
    "code,group",
    [
        ("STATUS_ENABLE", "active"),
        ("STATUS_LIMIT", "limited"),
        ("STATUS_DISABLE", "dead"),
        ("STATUS_CONFIRM_FAIL", "dead"),
        ("STATUS_CONFIRM_FAIL_END", "dead"),
        ("STATUS_CONFIRM_MODIFY_FAIL", "dead"),
        ("STATUS_PENDING_CONFIRM", "pending"),
        ("STATUS_WAIT_FOR_BPM_AUDIT", "pending"),
        ("STATUS_CONTRACT_PENDING", "pending"),
        ("", "unknown"),
        ("STATUS_SOMETHING_NEW", "unknown"),
        (None, "unknown"),
    ],
)
def test_status_groups(code, group):
    assert accstatus.group(code) == group


def test_acc_status_filter_on_campaigns_page(client, app):
    store, _api = _store_api(app)
    client.get("/campaigns?refresh=1&include_inactive=1")
    store.update_account_status({HN2: "STATUS_DISABLE"}, "2026-11-27 01:00:00")
    page = client.get("/campaigns?acc_status=dead").get_data(as_text=True)
    assert 'id="cm-acc-status"' in page
    rows = set(re.findall(r'data-adv="(\d+)"', page))
    assert rows <= {HN2}
    limited = client.get("/campaigns?acc_status=limited").get_data(as_text=True)
    assert set(re.findall(r'data-adv="(\d+)"', limited)) <= {LIMITED}
    assert "Trạng thái theo lần đọc lúc" in page


def test_status_refresh_reads_only_advertiser_info(client, app, monkeypatch):
    store, _api = _store_api(app)
    calls = []
    real = TikTokAPI._request

    def spy(self, method, path, **kw):
        calls.append((method, path))
        return real(self, method, path, **kw)

    monkeypatch.setattr(TikTokAPI, "_request", spy)
    token = _csrf(client)
    calls.clear()
    resp = client.post("/accounts/status-refresh", data={"csrf": token})
    assert resp.status_code in (302, 303)
    assert calls and set(calls) == {("GET", "/advertiser/info/")}
    meta = store.account_status_meta()
    assert meta[USD]["checked_at"] and not meta[USD]["error"]


def test_status_refresh_failure_keeps_old_status_and_marks_stale(app):
    store, _api = _store_api(app)
    store.update_account_status({HN2: "STATUS_LIMIT"}, "2026-11-27 01:00:00")

    class Broken:
        def advertiser_info(self, ids):
            raise TikTokError("network down")

    result = readjob.refresh_status(store, Broken())
    assert result["updated"] == 0 and result["failed"] == len(store.list_accounts())
    by_id = {row["advertiser_id"]: row for row in store.list_accounts()}
    assert by_id[HN2]["status"] == "STATUS_LIMIT"
    meta = store.account_status_meta()[HN2]
    assert meta["checked_at"] == "2026-11-27 01:00:00" and meta["error"]


def test_status_refresh_never_blanks_a_status(app):
    store, _api = _store_api(app)

    class Partial:
        def advertiser_info(self, ids):
            return {"list": [{"advertiser_id": USD, "status": "STATUS_DISABLE"}, {"advertiser_id": VND, "status": ""}]}

    readjob.refresh_status(store, Partial(), [USD, VND])
    by_id = {row["advertiser_id"]: row for row in store.list_accounts()}
    assert by_id[USD]["status"] == "STATUS_DISABLE"
    assert by_id[VND]["status"] == "STATUS_ENABLE"
    assert store.account_status_meta()[VND]["error"]


def test_catalog_sync_stamps_status_checked_at(client, app):
    store, _api = _store_api(app)
    token = _csrf(client, "/accounts")
    client.post("/sync", data={"csrf": token})
    meta = store.account_status_meta()
    assert meta and all(item["checked_at"] for item in meta.values())


def test_row_cap_pages(client, app, monkeypatch):
    import bulkedit

    store, _api = _store_api(app)
    client.get("/campaigns?refresh=1&include_inactive=1")
    rows = [
        {"object_id": str(9000 + i), "name": f"Dòng {i}", "status": "ENABLE", "budget": 100, "budget_mode": "BUDGET_MODE_DAY", "raw_json": "{}"}
        for i in range(3)
    ]
    store.replace_campaign_cache(USD, "campaign", rows, "2026-11-27 01:00:00")
    monkeypatch.setattr(bulkedit, "ROW_CAP", 2)
    page = client.get(f"/campaigns?advertiser_id={USD}").get_data(as_text=True)
    assert 'id="cm-pages"' in page and "Trang 1/2" in page
    assert len(re.findall(r"data-row ", page)) == 2
    second = client.get(f"/campaigns?advertiser_id={USD}&page=2").get_data(as_text=True)
    assert len(re.findall(r"data-row ", second)) == 1


def test_campaigns_page_reads_missing_accounts_in_background_not_inline(client, app, monkeypatch):
    """Lỗi thật 28/11: mở trang Chiến dịch đọc TikTok tuần tự trong request → trang đứng rất lâu."""
    import time as _t

    import bulkedit

    store, _api = _store_api(app)
    slow = []
    real = bulkedit._sync

    def slow_sync(*a, **kw):
        slow.append(a[2])
        _t.sleep(0.3)
        return real(*a, **kw)

    monkeypatch.setattr(bulkedit, "_sync", slow_sync)
    started = _t.time()
    html = client.get("/campaigns").get_data(as_text=True)
    assert _t.time() - started < 1.5  # không chờ đọc từng TK
    assert 'id="cm-job"' in html and "Đang đọc từ TikTok" in html
    job = re.search(r'data-job-id="([0-9a-f]+)"', html).group(1)
    readjob.wait_for(job, 30)
    # Đọc xong: mở lại không đọc nữa.
    again = client.get("/campaigns").get_data(as_text=True)
    assert "Đang đọc từ TikTok" not in again


def test_recent_read_error_is_not_retried_on_every_page_open(app):
    import bulkedit

    store, _api = _store_api(app)
    store.mark_account_sync(USD, "campaign", error="Advertiser is disabled")
    meta = store.account_sync_meta("campaign")[USD]
    assert bulkedit._recent_error(meta)
    assert not bulkedit._recent_error({"error": "x", "error_at": "2020-01-01 00:00:00"})
