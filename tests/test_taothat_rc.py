"""Tạo thật (bulk_mapping -> /bulk) với TKQC USD và identity AUTH_CODE thật.

Tái hiện 2 lỗi chặn nghiệm thu RC e84bf5c. Chỉ chạy trên mock; không gọi TikTok thật.
Chạy: cp tests_taothat.py <repo>/tests/test_taothat_rc.py && pytest -q tests/test_taothat_rc.py
"""

import json

from werkzeug.datastructures import MultiDict

import builder
from tests.test_qa_r18 import _csrf

A = "7200000000000002001"  # mock: có pixel + identity
B = "7200000000000002003"


def _form(**extra):
    """Đúng các field form 'Mẫu 1 – Thủ công – Chuyển đổi website' gửi (ngân sách nhóm QC, hàng ngày)."""
    data = {
        "name": "Mẫu 1",
        "mode": "manual",
        "objective": "WEB_CONVERSIONS",
        "status": "DISABLE",
        "campaign_name": "{account_name} {date}",
        "budget_level": "adgroup",
        "budget_type": "daily",
        "budget_VND": "200000",
        "budget_USD": "50",
        "budget_GBP": "50",
        "budget_EUR": "0",
        "bid_type": "lowest",
        "bid_VND": "0",
        "bid_USD": "0",
        "bid_GBP": "0",
        "bid_EUR": "0",
        "identity_mode": "tiktok",
        "pixel_mode": "single",
        "optimization_event": "COMPLETE_PAYMENT",
        "landing_url": "https://example.com",
        "ad_texts": "Quảng cáo",
        "video_id": "v1",
    }
    data.update(extra)
    return MultiDict(data)


def _save_template(store, **extra):
    return store.save_template("Mẫu 1", builder.form_to_template(_form(**extra)).as_dict())


def _set_currency(store, adv, currency):
    rows = store.list_accounts()
    for row in rows:
        if row["advertiser_id"] == adv:
            row["currency"] = currency
    store.replace_accounts(rows)


def _auth_code_identities(store, adv):
    """Như TKQC của user: chỉ có identity AUTH_CODE (Spark), không có TT_USER."""
    rows = [r for r in store.list_identities() if str(r.get("advertiser_id")) != adv]
    rows += [
        {"identity_id": "AUTH_CC_1", "advertiser_id": adv, "identity_type": "AUTH_CODE", "display_name": "Hàng Xịn Giá Đẹp"},
        {"identity_id": "AUTH_CC_2", "advertiser_id": adv, "identity_type": "AUTH_CODE", "display_name": "Trùm mã giảm giá 6868"},
    ]
    store.replace_identities(rows)


def _open_mapping(client, store, tid, ids):
    token = _csrf(client, "/campaigns/new")
    resp = client.post("/bulk_mapping", data={"csrf": token, "template_id": str(tid), "ids": ids})
    return token, resp.get_data(as_text=True)


def _start(client, token, adv, **fields):
    data = {"csrf": token, "action": "dry_run", "adv": adv, f"include_{adv}": "1", "job_name": "TT"}
    data.update(fields)
    return client.post("/bulk", data=data, follow_redirects=False)


def _job_from(resp, store):
    loc = resp.headers.get("Location") or ""
    assert "/jobs/" in loc, f"không tạo job, bị đẩy về {loc!r}"
    return store.get_job(int(loc.rstrip("/").split("/")[-1]))


def _items(job):
    raw = job.get("items") if "items" in job else job.get("items_json")
    return json.loads(raw) if isinstance(raw, str) else (raw or [])


def _spec(job):
    raw = job.get("spec") if "spec" in job else job.get("spec_json")
    return json.loads(raw) if isinstance(raw, str) else raw


def _effective(job, adv):
    """Giá trị đi vào payload: bulk.py dựng payload từ builder.merge(spec, overrides).
    Nếu bản sửa đổi chữ ký merge/resolver theo tài khoản, chỉ sửa helper này, KHÔNG sửa assert."""
    found = [i for i in _items(job) if i["advertiser_id"] == adv]
    assert found, f"TK {adv} bị bỏ khỏi job (bị chặn ở bước kiểm tra)"
    item = found[0]
    return builder.merge(_spec(job), item.get("overrides"))


# ---------------- Lỗi 1: ngân sách theo tiền tệ ----------------

def test_preview_usd_account_is_checked_with_its_usd_budget(client, app):
    store = app.extensions["adflow"]["store"]
    _set_currency(store, A, "USD")
    tid = _save_template(store, identity_mode="custom", custom_display_name="AdFlow")
    _, html = _open_mapping(client, store, tid, [A])
    assert "200,000.00 USD" not in html
    assert "vượt trần" not in html


def test_run_usd_account_sends_50_not_the_vnd_number(client, app):
    store = app.extensions["adflow"]["store"]
    _set_currency(store, A, "USD")
    tid = _save_template(store, identity_mode="custom", custom_display_name="AdFlow")
    token, _ = _open_mapping(client, store, tid, [A])
    job = _job_from(_start(client, token, A), store)
    merged = _effective(job, A)
    assert float(merged["adgroup"]["budget"]) == 50.0


def test_mixed_batch_each_account_gets_its_own_currency_budget(client, app):
    store = app.extensions["adflow"]["store"]
    _set_currency(store, A, "USD")  # B vẫn VND
    tid = _save_template(
        store,
        identity_mode="custom",
        custom_display_name="AdFlow",
        optimization_event="ADD_TO_CART",
    )
    token = _csrf(client, "/campaigns/new")
    client.post("/bulk_mapping", data={"csrf": token, "template_id": str(tid), "ids": [A, B]})
    resp = client.post(
        "/bulk",
        data={"csrf": token, "action": "dry_run", "adv": [A, B], f"include_{A}": "1", f"include_{B}": "1", "job_name": "TT"},
        follow_redirects=False,
    )
    job = _job_from(resp, store)
    assert float(_effective(job, A)["adgroup"]["budget"]) == 50.0
    assert float(_effective(job, B)["adgroup"]["budget"]) == 200000.0


def test_missing_budget_for_account_currency_blocks_instead_of_borrowing_vnd(client, app):
    store = app.extensions["adflow"]["store"]
    _set_currency(store, A, "USD")
    tid = _save_template(store, identity_mode="custom", custom_display_name="AdFlow", budget_USD="0")
    _, html = _open_mapping(client, store, tid, [A])
    assert "200,000.00 USD" not in html  # không mượn số VND, không mượn mặc định 200000
    assert "USD" in html and ("chưa có ngân sách" in html.lower() or "thiếu ngân sách" in html.lower())


def test_eur_budget_from_form_is_saved():
    tpl = builder.form_to_template(_form(budget_EUR="30"))
    assert tpl.budgets.get("EUR") == 30.0


# ---------------- Lỗi 2: identity chọn theo dòng ----------------

def test_preview_accepts_auth_code_identities_of_the_account(client, app):
    store = app.extensions["adflow"]["store"]
    _auth_code_identities(store, A)
    tid = _save_template(store)
    _, html = _open_mapping(client, store, tid, [A])
    assert "Không có tài khoản TikTok" not in html


def test_run_uses_the_identity_picked_in_the_row(client, app):
    store = app.extensions["adflow"]["store"]
    _auth_code_identities(store, A)
    tid = _save_template(store)
    token, _ = _open_mapping(client, store, tid, [A])
    job = _job_from(_start(client, token, A, **{f"identity_{A}": "AUTH_CODE|AUTH_CC_2||1"}), store)
    ad = _effective(job, A)["ad"]
    assert ad["identity_type"] == "AUTH_CODE"
    assert ad["identity_id"] == "AUTH_CC_2"


def test_row_identity_not_owned_by_account_is_rejected(client, app):
    store = app.extensions["adflow"]["store"]  # A có TT_USER thật trong mock
    tid = _save_template(store)
    token, _ = _open_mapping(client, store, tid, [A])
    resp = _start(client, token, A, **{f"identity_{A}": "TT_USER|TT_KHAC_CUA_TK_KHAC||1"})
    loc = resp.headers.get("Location") or ""
    if "/jobs/" in loc:
        ad = _effective(_job_from(resp, store), A)["ad"]
        assert ad["identity_id"] != "TT_KHAC_CUA_TK_KHAC", "identity giả mạo đi thẳng vào payload"


def test_cost_cap_bid_uses_the_account_currency():
    spec = builder.template_to_spec(builder.form_to_template(_form(bid_type="cost_cap", bid_USD="1.5", bid_VND="9000")))
    resolved, error = builder.spec_for_account(spec, {"advertiser_id": A, "currency": "USD"})
    assert error == ""
    assert resolved["adgroup"]["bid_price"] == 1.5
    assert resolved["adgroup"]["conversion_bid_price"] == 1.5
    assert resolved["adgroup"]["bid_price"] != 9000


def test_bc_auth_tt_carries_authorized_bc_id(client, app):
    store = app.extensions["adflow"]["store"]
    rows = [r for r in store.list_identities() if str(r.get("advertiser_id")) != A]
    rows.append({
        "identity_id": "BC_SPARK_1",
        "advertiser_id": A,
        "identity_type": "BC_AUTH_TT",
        "display_name": "BC Spark",
        "identity_authorized_bc_id": "7100000000000001001",
    })
    store.replace_identities(rows)
    tid = _save_template(store)
    token, _ = _open_mapping(client, store, tid, [A])
    posted = f"identity_{A}"
    job = _job_from(_start(client, token, A, **{posted: "BC_AUTH_TT|BC_SPARK_1|7100000000000001001|1"}), store)
    ad = _effective(job, A)["ad"]
    assert ad["identity_type"] == "BC_AUTH_TT"
    assert ad["identity_id"] == "BC_SPARK_1"
    assert ad.get("identity_authorized_bc_id") == "7100000000000001001"
    body = builder.payloads(A, builder.merge(_spec(job), [i for i in _items(job) if i["advertiser_id"] == A][0].get("overrides")))
    creative = (body["ad"].get("creatives") or [{}])[0]
    assert creative.get("identity_authorized_bc_id") == "7100000000000001001"


USD = "7200000000000002010"


def test_form_that_posts_only_vnd_does_not_keep_a_hidden_usd_budget():
    tpl = builder.form_to_template({"name": "x", "objective": "TRAFFIC", "budget_VND": "300000"})
    assert tpl.budgets == {"VND": 300000.0, "USD": 0.0, "GBP": 0.0, "EUR": 0.0}
    spec = builder.template_to_spec(tpl)
    _resolved, error = builder.spec_for_account(spec, {"advertiser_id": A, "currency": "USD"})
    assert error == "Mẫu chưa có ngân sách USD."


def test_stored_template_without_budgets_blocks_vnd_and_sends_nothing(client, app):
    import mock_tiktok

    store = app.extensions["adflow"]["store"]
    tid = store.save_template(
        "Không ngân sách",
        {
            "objective": "TRAFFIC",
            "mode": "manual",
            "campaign_name": "Trong",
            "identity_mode": "custom",
            "custom_display_name": "AdFlow",
            "video_id": "v1",
            "landing_url": "https://example.com",
            "ad_texts": ["x"],
            "budget_level": "adgroup",
        },
    )
    token, html = _open_mapping(client, store, tid, [A])
    assert "Mẫu chưa có ngân sách VND." in html
    before = len(mock_tiktok.STATE["campaigns"])
    resp = _start(client, token, A)
    assert "/jobs/" not in (resp.headers.get("Location") or "")
    assert len(mock_tiktok.STATE["campaigns"]) == before


def test_usd_auth_code_account_run_sends_50_and_auth_code(client, app):
    import time

    from tiktok_api import TikTokAPI

    store = app.extensions["adflow"]["store"]
    store.save_video_binding("v1", USD, "v1")
    tid = _save_template(store)
    token, html = _open_mapping(client, store, tid, [USD])
    assert "Tài khoản không có pixel hợp lệ" not in html
    sent = {}
    original_group = TikTokAPI.adgroup_create
    original_ad = TikTokAPI.ad_create

    def group(self, body):
        sent["adgroup"] = body
        return original_group(self, body)

    def ad(self, body):
        sent["ad"] = body
        return original_ad(self, body)

    TikTokAPI.adgroup_create = group
    TikTokAPI.ad_create = ad
    try:
        resp = client.post(
            "/bulk",
            data={
                "csrf": token,
                "action": "run",
                "adv": USD,
                f"include_{USD}": "1",
                "job_name": "TTUSD",
                f"identity_{USD}": "AUTH_CODE|AUTH_USD_1||1",
            },
            follow_redirects=False,
        )
        job = _job_from(resp, store)
        deadline = time.time() + 8
        while time.time() < deadline:
            fresh = store.get_job(job["id"])
            if fresh and fresh["status"] in ("success", "failed", "partial"):
                job = fresh
                break
            time.sleep(0.05)
    finally:
        TikTokAPI.adgroup_create = original_group
        TikTokAPI.ad_create = original_ad
    assert float((sent.get("adgroup") or {}).get("budget") or 0) == 50.0, job["items"][0].get("error")
    creative = ((sent.get("ad") or {}).get("creatives") or [{}])[0]
    assert creative.get("identity_type") == "AUTH_CODE"
    assert creative.get("identity_id") == "AUTH_USD_1"


def test_dry_run_api_uses_the_account_currency_not_a_unitless_number(client, app):
    store = app.extensions["adflow"]["store"]
    _set_currency(store, A, "USD")
    token = _csrf(client, "/accounts")
    with client.session_transaction() as sess:
        sess["selected"] = [A]
        sess["csrf"] = token
    response = client.post(
        "/api/dry-run",
        data={"csrf": token, "campaign_name": "Qua form", "budget": "200000", "objective_type": "TRAFFIC"},
    )
    body = response.get_json()
    assert "Mẫu chưa có ngân sách USD." in (body.get("errors") or [])
    assert body.get("payloads") in ({}, None) or "campaign" not in (body.get("payloads") or {})


def test_runner_refuses_a_stored_identity_the_account_does_not_own(app):
    store = app.extensions["adflow"]["store"]
    spec = builder.template_to_spec(builder.form_to_template(_form(identity_mode="custom", custom_display_name="AdFlow")))
    item = {
        "advertiser_id": A,
        "overrides": {"_item_index": 0, "budget": "200000", "identity_type": "TT_USER", "identity_id": "TT_KHAC_CUA_TK_KHAC"},
    }
    result = app.extensions["adflow"]["jobs"].runner.call(item, spec, dry_run=False)
    assert result.get("ok") is False
    assert result.get("created", {}).get("campaign_id") in ("", None)
    assert any("không thuộc" in err.lower() or "quyền" in err.lower() for err in result.get("errors") or []), result


def test_budget_change_uses_the_advertiser_currency_and_blocks_unknown(app):
    from writeplan import prepare

    store = app.extensions["adflow"]["store"]
    blocked = prepare(store, "bulk", [{"field": "budget", "level": "adgroup", "currency": "", "advertiser_id": A, "new": 1000, "old": 800}], "test")
    assert blocked["rows"][0]["verdict"] == "block"
    assert "Chưa đọc được tiền tệ" in blocked["rows"][0]["reasons"][0]
    usd = prepare(store, "bulk", [{"field": "budget", "level": "adgroup", "currency": "USD", "advertiser_id": A, "new": 5, "old": 4}], "test")
    assert usd["rows"][0]["verdict"] == "block"
    assert "USD" in usd["rows"][0]["reasons"][0]
    assert "200" not in usd["rows"][0]["reasons"][0] or "tối thiểu" in usd["rows"][0]["reasons"][0]


def test_shared_draft_does_not_keep_a_vnd_number_for_other_currencies():
    spec = builder.template_to_spec(builder.form_to_template(_form()))
    assert float(spec["campaign"].get("budget") or 0) == 0
    assert float(spec["adgroup"].get("budget") or 0) == 0
    assert spec["campaign"]["budget_by_currency"]["USD"] == 50
    fresh = builder.empty_spec()
    assert float(fresh["campaign"]["budget"]) == 0
    assert float(fresh["adgroup"]["budget"]) == 0


def test_all_four_currencies_resolve_from_their_own_amounts(app):
    store = app.extensions["adflow"]["store"]
    spec = builder.template_to_spec(
        builder.form_to_template(_form(budget_VND="200000", budget_USD="50", budget_GBP="40", budget_EUR="30"))
    )
    expected = {
        A: ("VND", 200000.0),
        USD: ("USD", 50.0),
        "7200000000000002011": ("GBP", 40.0),
        "7200000000000002012": ("EUR", 30.0),
    }
    for adv, (cur, amount) in expected.items():
        account = next(row for row in store.list_accounts() if row["advertiser_id"] == adv)
        assert account["currency"] == cur
        resolved, error = builder.spec_for_account(spec, account)
        assert error == "", error
        assert float(resolved["adgroup"]["budget"]) == amount


def test_override_on_a_spec_without_a_currency_map_does_not_send_the_flat_number(client, app):
    """Job cũ không map: override 200000 không được xoá lỗi thiếu USD, kể cả khi trần USD rất cao."""
    import time

    import mock_tiktok
    from tiktok_api import TikTokAPI

    store = app.extensions["adflow"]["store"]
    store.save_video_binding("v1", USD, "v1")
    tid = _save_template(store, identity_mode="custom", custom_display_name="AdFlow")
    token, _ = _open_mapping(client, store, tid, [USD])
    job = _job_from(_start(client, token, USD), store)
    deadline = time.time() + 8
    while time.time() < deadline:
        fresh = store.get_job(job["id"])
        if fresh and fresh["status"] in ("success", "failed", "partial"):
            job = fresh
            break
        time.sleep(0.05)
    assert job["status"] == "success", (job.get("items") or [{}])[0].get("error")
    spec = _spec(job)
    spec.get("campaign", {}).pop("budget_by_currency", None)
    spec.get("adgroup", {}).pop("bid_by_currency", None)
    spec["campaign"]["budget"] = 200000
    spec["adgroup"]["budget"] = 200000
    item = job["items"][0]
    overrides = dict(item.get("overrides") or {})
    overrides["budget"] = "200000"
    store._write("UPDATE jobs SET spec_json = ? WHERE id = ?", (json.dumps(spec, ensure_ascii=False), job["id"]))
    store._write(
        "UPDATE job_items SET overrides_json = ? WHERE id = ?",
        (json.dumps(overrides, ensure_ascii=False), item["id"]),
    )
    store.set_setting(
        "budget_guard",
        json.dumps({"max_daily": {"campaign": {"USD": 1_000_000}, "adgroup": {"USD": 1_000_000}}, "zero_factor": 5}),
    )
    bare, bare_error = builder.spec_for_account(
        spec, {"advertiser_id": USD, "currency": "USD"}, override_budget="200000"
    )
    assert "Mẫu chưa có ngân sách USD." in bare_error
    assert float((bare.get("adgroup") or {}).get("budget") or 0) != 200000.0
    mapped = builder.template_to_spec(builder.form_to_template(_form(budget_level="adgroup")))
    kept, kept_error = builder.spec_for_account(
        mapped, {"advertiser_id": USD, "currency": "USD"}, override_budget="80"
    )
    assert kept_error == ""
    assert float(kept["adgroup"]["budget"]) == 80.0
    before = len(mock_tiktok.STATE["campaigns"])
    sent = []
    original = TikTokAPI.adgroup_create

    def group(self, body):
        sent.append(body.get("budget"))
        return original(self, body)

    TikTokAPI.adgroup_create = group
    try:
        page = client.post(
            f"/jobs/{job['id']}/run-real",
            data={"csrf": token, "guard_confirm": "1"},
            follow_redirects=True,
        )
    finally:
        TikTokAPI.adgroup_create = original
    assert "Mẫu chưa có ngân sách USD." in page.get_data(as_text=True)
    assert sent == []
    assert len(mock_tiktok.STATE["campaigns"]) == before
    assert not any(float((row.get("budget") or 0)) == 200000 for row in mock_tiktok.STATE.get("adgroups") or [])


def test_shopping_event_on_a_payment_only_pixel_is_not_sent(client, app):
    """Event không thuộc pixel thì không có dòng job và không gửi campaign/adgroup/ad."""
    import mock_tiktok
    from tiktok_api import TikTokAPI

    store = app.extensions["adflow"]["store"]
    store.save_video_binding("v1", USD, "v1")
    sent = {"n": 0}
    originals = (TikTokAPI.campaign_create, TikTokAPI.adgroup_create, TikTokAPI.ad_create)

    def wrap(original):
        def spy(self, body):
            sent["n"] += 1
            return original(self, body)

        return spy

    TikTokAPI.campaign_create = wrap(originals[0])
    TikTokAPI.adgroup_create = wrap(originals[1])
    TikTokAPI.ad_create = wrap(originals[2])
    try:
        tid = _save_template(store, optimization_event="SHOPPING")
        token, _ = _open_mapping(client, store, tid, [USD])
        before_jobs = len(store.list_jobs())
        before = len(mock_tiktok.STATE["campaigns"])
        blocked = client.post(
            "/bulk",
            data={"csrf": token, "action": "run", "adv": USD, f"include_{USD}": "1", "job_name": "Sai event", "guard_confirm": "1"},
            follow_redirects=False,
        )
        assert "/jobs/" not in (blocked.headers.get("Location") or "")
        page = client.get(blocked.headers["Location"]).get_data(as_text=True)
        assert "Sự kiện tối ưu không thuộc pixel" in page
        assert len(store.list_jobs()) == before_jobs
        assert len(mock_tiktok.STATE["campaigns"]) == before

        tid_ok = _save_template(store, optimization_event="COMPLETE_PAYMENT")
        token_ok, _ = _open_mapping(client, store, tid_ok, [USD])
        posted = client.post(
            "/bulk",
            data={
                "csrf": token_ok,
                "action": "run",
                "adv": USD,
                f"include_{USD}": "1",
                "job_name": "Event form",
                "guard_confirm": "1",
                f"event_{USD}": "SHOPPING",
            },
            follow_redirects=False,
        )
        assert "/jobs/" not in (posted.headers.get("Location") or "")
        posted_page = client.get(posted.headers["Location"]).get_data(as_text=True)
        assert "Sự kiện tối ưu không thuộc pixel" in posted_page
        assert len(store.list_jobs()) == before_jobs
        assert sent["n"] == 0
        assert len(mock_tiktok.STATE["adgroups"]) == 0 or all(
            str((row.get("optimization_event") or "")) != "SHOPPING" for row in mock_tiktok.STATE["adgroups"]
        )
    finally:
        TikTokAPI.campaign_create, TikTokAPI.adgroup_create, TikTokAPI.ad_create = originals


def test_posted_row_budget_cannot_replace_the_currency_map(client, app):
    """budget_<tk> trên form không được đổi số của map. Map USD 50 thì payload là 50, không phải 200000."""
    import time

    from tiktok_api import TikTokAPI

    store = app.extensions["adflow"]["store"]
    store.save_video_binding("v1", USD, "v1")
    store.set_setting(
        "budget_guard",
        json.dumps({"max_daily": {"campaign": {"USD": 1_000_000}, "adgroup": {"USD": 1_000_000}}, "zero_factor": 5}),
    )
    tid = _save_template(store)
    token, _ = _open_mapping(client, store, tid, [USD])
    sent = []
    original = TikTokAPI.adgroup_create

    def group(self, body):
        sent.append(float(body.get("budget") or 0))
        return original(self, body)

    TikTokAPI.adgroup_create = group
    try:
        resp = client.post(
            "/bulk",
            data={
                "csrf": token,
                "action": "run",
                "adv": USD,
                f"include_{USD}": "1",
                "job_name": "L1",
                "guard_confirm": "1",
                f"budget_{USD}": "200000",
            },
            follow_redirects=False,
        )
        if "/jobs/" in (resp.headers.get("Location") or ""):
            job = _job_from(resp, store)
            deadline = time.time() + 8
            while time.time() < deadline:
                fresh = store.get_job(job["id"])
                if fresh and fresh["status"] in ("success", "failed", "partial"):
                    break
                time.sleep(0.05)
    finally:
        TikTokAPI.adgroup_create = original
    assert 200000.0 not in sent
    assert sent == [50.0]
    with client.session_transaction() as sess:
        sess["selected"] = [USD]
        sess["csrf"] = token
    dry = client.post(
        "/api/dry-run",
        data={
            "csrf": token,
            "campaign_name": "Qua form",
            "objective_type": "TRAFFIC",
            "adgroup_name": "Nhom",
            "ad_name": "QC",
            "budget_USD": "50",
            "budget_VND": "200000",
            f"budget_{USD}": "200000",
            "landing_page_url": "https://example.com",
            "video_id": "v1",
            "display_name": "AdFlow",
            "ad_text": "Noi dung",
            "location_ids": "704000000000000001",
            "placements": "PLACEMENT_TIKTOK",
        },
    )
    body = dry.get_json()
    payloads = body.get("payloads") or {}
    amounts = [
        float((payloads.get("adgroup") or {}).get("budget") or 0),
        float((payloads.get("campaign") or {}).get("budget") or 0),
    ]
    assert 200000.0 not in amounts
    assert 50.0 in amounts


def test_unposted_pixel_does_not_switch_away_from_the_preview(client, app):
    """Pixel đứng sau theo tên có event, nhưng preview chọn pixel đứng trước. Không post pixel thì không đổi sang pixel sau."""
    import re

    import mock_tiktok
    from tiktok_api import TikTokAPI

    store = app.extensions["adflow"]["store"]
    store.save_video_binding("v1", USD, "v1")
    pixels = store.list_pixels()
    pixels.append(
        {
            "pixel_id": "7300000000000003888",
            "pixel_code": "PIXELZZZ",
            "pixel_name": "ZZZ Shop Pixel",
            "name": "ZZZ Shop Pixel",
            "bc_id": "7100000000000001002",
            "advertiser_id": USD,
            "events": [{"event_type": "SHOPPING", "optimization_event": "SHOPPING"}],
            "linked_advertiser_ids": [USD],
        }
    )
    store.replace_pixels(pixels)
    tid = _save_template(store, optimization_event="SHOPPING")
    token, html = _open_mapping(client, store, tid, [USD])
    chunk = html[html.find(f'name="pixel_{USD}"') :]
    selected = re.search(r'value="(\d+)"[^>]*selected', chunk)
    assert selected, chunk[:400]
    assert selected.group(1) == "7300000000000003010"
    before = len(store.list_jobs())
    sent = []
    originals = (TikTokAPI.campaign_create, TikTokAPI.adgroup_create, TikTokAPI.ad_create)

    def wrap(original):
        def spy(self, body):
            sent.append(body)
            return original(self, body)

        return spy

    TikTokAPI.campaign_create = wrap(originals[0])
    TikTokAPI.adgroup_create = wrap(originals[1])
    TikTokAPI.ad_create = wrap(originals[2])
    try:
        blocked = client.post(
            "/bulk",
            data={"csrf": token, "action": "run", "adv": USD, f"include_{USD}": "1", "job_name": "Khong doi pixel", "guard_confirm": "1"},
            follow_redirects=False,
        )
        assert "/jobs/" not in (blocked.headers.get("Location") or "")
        page = client.get(blocked.headers["Location"]).get_data(as_text=True)
        assert "Sự kiện tối ưu không thuộc pixel đã chọn." in page
        assert len(store.list_jobs()) == before
        assert sent == []
        assert not any("7300000000000003888" in str(body) for body in sent)
        assert len(mock_tiktok.STATE["campaigns"]) == 0 or all(
            str(row.get("advertiser_id") or "") != USD or "SHOPPING" not in str(row) for row in mock_tiktok.STATE["adgroups"]
        )
    finally:
        TikTokAPI.campaign_create, TikTokAPI.adgroup_create, TikTokAPI.ad_create = originals


def test_run_real_blocks_when_the_pixel_loses_the_stored_event(client, app):
    """Dry-run hợp lệ, rồi pixel mất event: run-real không gửi event cũ."""
    import time

    from tiktok_api import TikTokAPI

    store = app.extensions["adflow"]["store"]
    store.save_video_binding("v1", USD, "v1")
    tid = _save_template(store, optimization_event="COMPLETE_PAYMENT")
    token, _ = _open_mapping(client, store, tid, [USD])
    job = _job_from(_start(client, token, USD), store)
    deadline = time.time() + 8
    while time.time() < deadline:
        fresh = store.get_job(job["id"])
        if fresh and fresh["status"] in ("success", "failed", "partial"):
            job = fresh
            break
        time.sleep(0.05)
    assert job["status"] == "success", (job.get("items") or [{}])[0].get("error")
    assert str(job["items"][0]["overrides"].get("pixel_id") or "") == "7300000000000003010"
    pixels = store.list_pixels()
    for row in pixels:
        if str(row.get("pixel_id")) == "7300000000000003010":
            row["events"] = [{"event_type": "SHOPPING", "optimization_event": "SHOPPING"}]
    store.replace_pixels(pixels)
    before_jobs = len(store.list_jobs())
    sent = []
    original = TikTokAPI.adgroup_create

    def group(self, body):
        sent.append(body)
        return original(self, body)

    TikTokAPI.adgroup_create = group
    try:
        page = client.post(
            f"/jobs/{job['id']}/run-real",
            data={"csrf": token, "guard_confirm": "1"},
            follow_redirects=True,
        )
    finally:
        TikTokAPI.adgroup_create = original
    html = page.get_data(as_text=True)
    assert "Sự kiện tối ưu không thuộc pixel đã chọn." in html
    assert sent == []
    assert len(store.list_jobs()) == before_jobs
    assert all(str(body.get("optimization_event") or "") != "COMPLETE_PAYMENT" for body in sent)


def test_hidden_and_optional_objectives_do_not_attach_a_pixel(client, app):
    """REACH/VIDEO_VIEWS không dùng pixel. TRAFFIC không tự lấy pixel đầu nếu không post."""
    from tiktok_api import TikTokAPI

    store = app.extensions["adflow"]["store"]
    sent = []
    original = TikTokAPI.adgroup_create

    def group(self, body):
        sent.append(body)
        return original(self, body)

    TikTokAPI.adgroup_create = group
    try:
        for objective in ("REACH", "VIDEO_VIEWS", "TRAFFIC"):
            for adv in (A, B):
                sent.clear()
                tid = _save_template(
                    store,
                    objective=objective,
                    identity_mode="custom",
                    custom_display_name="AdFlow",
                    video_id="v",
                    optimization_event="",
                )
                token, html = _open_mapping(client, store, tid, [adv])
                with client.session_transaction() as sess:
                    draft_id = sess.get("wizard_draft_id") or ""
                draft = store.get_wizard_draft(draft_id)
                account = next(row for row in store.list_accounts() if row["advertiser_id"] == adv)
                pixel, error = builder.resolve_pixel_event(draft["spec"], account, store.list_pixels())
                assert pixel is None and error == "", (objective, adv, pixel, error)
                assert f'name="pixel_{adv}"' not in html or "selected" not in html[html.find(f'name="pixel_{adv}"') : html.find(f'name="pixel_{adv}"') + 800]
                resp = client.post(
                    "/bulk",
                    data={"csrf": token, "action": "run", "adv": adv, f"include_{adv}": "1", "job_name": objective, "guard_confirm": "1"},
                    follow_redirects=False,
                )
                assert "/jobs/" in (resp.headers.get("Location") or ""), (objective, adv, resp.headers.get("Location"))
                job = _job_from(resp, store)
                deadline = __import__("time").time() + 8
                while __import__("time").time() < deadline:
                    fresh = store.get_job(job["id"])
                    if fresh and fresh["status"] in ("success", "failed", "partial"):
                        job = fresh
                        break
                    __import__("time").sleep(0.05)
                assert job["status"] == "success", (objective, adv, (job.get("items") or [{}])[0].get("error"))
                assert sent, (objective, adv)
                assert "pixel_id" not in sent[-1], (objective, adv, sent[-1].get("pixel_id"))
    finally:
        TikTokAPI.adgroup_create = original


def test_deleted_pixel_is_not_replaced(client, app):
    """Pixel đã lưu bị xoá thì không gửi, kể cả khi TK còn pixel khác bắn được event."""
    import time

    from tiktok_api import TikTokAPI

    store = app.extensions["adflow"]["store"]
    store.save_video_binding("v1", USD, "v1")
    tid = _save_template(store, optimization_event="COMPLETE_PAYMENT")
    token, _ = _open_mapping(client, store, tid, [USD])
    job = _job_from(_start(client, token, USD), store)
    deadline = time.time() + 8
    while time.time() < deadline:
        fresh = store.get_job(job["id"])
        if fresh and fresh["status"] in ("success", "failed", "partial"):
            job = fresh
            break
        time.sleep(0.05)
    assert job["status"] == "success", (job.get("items") or [{}])[0].get("error")
    original_pixels = store.list_pixels()
    sent = []
    originals = (TikTokAPI.campaign_create, TikTokAPI.adgroup_create, TikTokAPI.ad_create)

    def wrap(original):
        def spy(self, body):
            sent.append(body)
            return original(self, body)

        return spy

    TikTokAPI.campaign_create = wrap(originals[0])
    TikTokAPI.adgroup_create = wrap(originals[1])
    TikTokAPI.ad_create = wrap(originals[2])
    try:
        def drop(keep_other: bool) -> None:
            rows = []
            for row in original_pixels:
                if str(row.get("pixel_id")) == "7300000000000003010":
                    continue
                if str(row.get("advertiser_id")) == USD or USD in [str(item) for item in (row.get("linked_advertiser_ids") or [])]:
                    if not keep_other:
                        continue
                rows.append(row)
            if keep_other:
                rows.append(
                    {
                        "pixel_id": "7300000000000003777",
                        "pixel_code": "PIXELALT",
                        "pixel_name": "Pixel USD khac",
                        "name": "Pixel USD khac",
                        "bc_id": "7100000000000001002",
                        "advertiser_id": USD,
                        "events": [{"event_type": "COMPLETE_PAYMENT", "optimization_event": "COMPLETE_PAYMENT"}],
                        "linked_advertiser_ids": [USD],
                    }
                )
            store.replace_pixels(rows)

        for keep_other in (False, True):
            sent.clear()
            drop(keep_other)
            page = client.post(f"/jobs/{job['id']}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
            html = page.get_data(as_text=True)
            assert "Pixel đã chọn không còn thuộc tài khoản này." in html, html[html.find("af-alert"):html.find("af-alert") + 400]
            assert sent == []
            store.update_item(job["items"][0]["id"], "failed", error="thu")
            sent.clear()
            retried = client.post(f"/jobs/{job['id']}/retry", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
            assert "Pixel đã chọn không còn thuộc tài khoản này." in retried.get_data(as_text=True)
            assert sent == []
            result = app.extensions["adflow"]["jobs"].runner.call(store.get_job(job["id"])["items"][0], store.get_job(job["id"])["spec"], dry_run=False)
            assert result.get("ok") is False
            assert any("không còn thuộc" in err for err in result.get("errors") or [])
            assert sent == []
            store.update_item(job["items"][0]["id"], "success", error=None, result=job["items"][0].get("result"))
    finally:
        TikTokAPI.campaign_create, TikTokAPI.adgroup_create, TikTokAPI.ad_create = originals
        store.replace_pixels(original_pixels)


def test_complete_payment_blocks_the_account_without_switching(client, app):
    """COMPLETE_PAYMENT: B không có pixel bắn được thì bị chặn, A vẫn gửi đúng pixel xem trước."""
    import time

    from tiktok_api import TikTokAPI

    store = app.extensions["adflow"]["store"]
    store.save_video_binding("v", A, "v")
    _set_currency(store, A, "USD")
    pixels = store.list_pixels()
    for row in pixels:
        links = [str(item) for item in (row.get("linked_advertiser_ids") or []) if str(item) != B]
        events = {builder.event_code(ev) for ev in (row.get("events") or [])}
        if "COMPLETE_PAYMENT" in events:
            row["linked_advertiser_ids"] = links
            if str(row.get("advertiser_id")) == B:
                row["advertiser_id"] = A
    store.replace_pixels(pixels)
    tid = _save_template(store, identity_mode="custom", custom_display_name="AdFlow", video_id="v", optimization_event="COMPLETE_PAYMENT")
    token, _ = _open_mapping(client, store, tid, [A, B])
    sent = []
    original = TikTokAPI.adgroup_create

    def group(self, body):
        sent.append(body)
        return original(self, body)

    TikTokAPI.adgroup_create = group
    try:
        resp = client.post(
            "/bulk",
            data={
                "csrf": token,
                "action": "run",
                "adv": [A, B],
                f"include_{A}": "1",
                f"include_{B}": "1",
                "job_name": "Khong doi",
                "guard_confirm": "1",
            },
            follow_redirects=True,
        )
        html = resp.get_data(as_text=True)
        assert "Sự kiện tối ưu không thuộc pixel đã chọn." in html
        assert "Bỏ qua:" in html
        deadline = time.time() + 8
        job = store.list_jobs()[0]
        while time.time() < deadline and job["status"] not in ("success", "failed", "partial"):
            time.sleep(0.05)
            job = store.get_job(job["id"])
        advertisers = {str(body.get("advertiser_id") or "") for body in sent}
        assert A in advertisers
        assert B not in advertisers
        mine = [body for body in sent if str(body.get("advertiser_id") or "") == A]
        assert mine and "pixel_id" in mine[0]
        assert float(mine[0].get("budget") or 0) == 50.0
        assert all(str(body.get("pixel_id") or "") != "7300000000000003999" for body in sent)
    finally:
        TikTokAPI.adgroup_create = original


def test_pixel_list_failure_on_run_real_is_vietnamese(client, app, monkeypatch):
    import time

    from tiktok_api import TikTokAPI

    store = app.extensions["adflow"]["store"]
    store.save_video_binding("v1", USD, "v1")
    tid = _save_template(store, optimization_event="COMPLETE_PAYMENT")
    token, _ = _open_mapping(client, store, tid, [USD])
    job = _job_from(_start(client, token, USD), store)
    deadline = time.time() + 8
    while time.time() < deadline:
        fresh = store.get_job(job["id"])
        if fresh and fresh["status"] in ("success", "failed", "partial"):
            job = fresh
            break
        time.sleep(0.05)
    assert job["status"] == "success"
    sent = []
    original = TikTokAPI.campaign_create

    def camp(self, body):
        sent.append(body)
        return original(self, body)

    TikTokAPI.campaign_create = camp
    monkeypatch.setattr(store, "list_pixels", lambda: (_ for _ in ()).throw(RuntimeError("db")))
    try:
        page = client.post(f"/jobs/{job['id']}/run-real", data={"csrf": token, "guard_confirm": "1"}, follow_redirects=True)
    finally:
        TikTokAPI.campaign_create = original
    assert page.status_code != 500
    assert "Không đọc được" in page.get_data(as_text=True)
    assert sent == []
