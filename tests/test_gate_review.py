"""C1, C2 và Q1–Q5. Các test này đỏ khi cổng không kiểm tra trước từng lần gửi."""

import ast
import json
from pathlib import Path

import mock_tiktok
import pytest
from appconfig import bind_runtime_config
from tests.test_m2_bulk_edit import _api, _campaign, _csrf, _plans, _preview, _refresh
from tests.test_qa_r18 import _spec
from tiktok_api import TikTokAPI, TikTokPartial

ROOT = Path(__file__).resolve().parents[1]
A = "7200000000000002001"

# /stopall là người bấm «Dừng tất cả». Mọi DISABLE tự động khác phải đứng khi công tắc tắt.
STOPALL_CALLERS = {
    "telegram_webhook": "Telegram /stopall và /stop",
    "_stop_all": "nút Dừng tất cả và /stopall, cùng cửa sổ emergency_stop",
}


def _live_off(app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    store.set_setting("allow_live_bulk_writes", "0")
    bind_runtime_config(None)
    monkeypatch.setenv("ADFLOW_MODE", "live")
    return store


def _minimums(store, campaign_vnd: int):
    store.set_setting(
        "budget_minimums",
        json.dumps({
            "campaign_daily": {"USD": 50, "GBP": 50, "EUR": 50, "VND": campaign_vnd},
            "adgroup_daily": {"USD": 20, "GBP": 20, "EUR": 20, "VND": 200_000},
        }),
    )


def test_c1_new_warn_between_chunks_is_not_sent(client, app, monkeypatch):
    """P1: preview +10% là ok. Giữa các chunk mức tối thiểu tăng thành cảnh báo mới. Chỉ chunk đầu được gửi."""
    import bulkedit
    import money_gateway

    store, api = _api(app)
    seed = money_gateway.open_test_seed()
    try:
        ids = [_campaign(api, A, f"C1-{index}", budget=1_000_000) for index in range(3)]
    finally:
        money_gateway.close_test_seed(seed)
    money_gateway.suspend_seed()
    _refresh(client)
    token = _csrf(client, "/campaigns")
    preview = _preview(client, token, "campaign", [f"{A}:{item}" for item in ids], "budget", budget_op="inc_pct", budget_value="10")
    assert preview.status_code == 200
    plan = _plans(store)[0]
    rows = json.loads(plan["items_json"])
    assert rows and all(row.get("verdict") == "ok" for row in rows)
    pauses = {"n": 0}

    def pause():
        pauses["n"] += 1
        if pauses["n"] == 1:
            _minimums(store, 2_000_000)

    monkeypatch.setattr(bulkedit, "pause_between_batches", pause)
    before = len(mock_tiktok.campaign_budget_calls())
    done = client.post(
        "/campaigns/bulk/execute",
        data={"csrf": token, "plan_id": plan["plan_id"], "digest": plan["digest"], "second_confirm": "0"},
    )
    assert done.status_code == 302
    sent = mock_tiktok.campaign_budget_calls()[before:]
    assert len(sent) == 1
    logs = store.list_changes({"plan_id": plan["plan_id"]}, limit=20)
    blocked = [row for row in logs if row.get("outcome") == "blocked"]
    assert len(blocked) == 2
    assert all("Có cảnh báo Budget Guard mới. Hãy xem trước lại và xác nhận lần 2." in (row.get("tiktok_message") or row.get("guard_reasons") or "") for row in blocked)


def test_c1_no_confirmed_true_with_a_verdict_list():
    """Không còn authorize_money_write(danh sách khác rỗng, confirmed=True) và không hard-code user_confirmed=True."""
    violations = []
    for path in ROOT.rglob("*.py"):
        if "tests" in path.parts or path.name.startswith("test_"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else (func.id if isinstance(func, ast.Name) else "")
            if name == "authorize_money_write":
                confirmed = next((kw.value for kw in node.keywords if kw.arg == "confirmed"), None)
                verdicts = node.args[0] if node.args else None
                nonempty = not (isinstance(verdicts, ast.List) and not verdicts.elts)
                if isinstance(confirmed, ast.Constant) and confirmed.value is True and nonempty:
                    violations.append(f"{path.relative_to(ROOT)}:{node.lineno} confirmed=True")
            if name == "Intent":
                flag = next((kw.value for kw in node.keywords if kw.arg == "user_confirmed"), None)
                kind = next((kw.value for kw in node.keywords if kw.arg == "kind"), None)
                delete = isinstance(kind, ast.Constant) and kind.value == "delete"
                if isinstance(flag, ast.Constant) and flag.value is True and not delete:
                    violations.append(f"{path.relative_to(ROOT)}:{node.lineno} user_confirmed=True")
    assert violations == []


def test_c2_late_sweeper_cannot_detach_a_create_from_its_job(app, monkeypatch):
    """P5: sau campaign_create xuất hiện cảnh báo mới. Sweeper xoá job id trên runner cũng không được gửi adgroup."""
    store = app.extensions["adflow"]["store"]
    jobs = app.extensions["adflow"]["jobs"]
    spec = _spec("C2")
    spec["adgroup"]["budget"] = 1_000_000
    spec["adgroup"]["budget_mode"] = "BUDGET_MODE_DAY"
    job_id = store.create_job("C2", spec, [{"advertiser_id": A, "overrides": {"budget": "1000000", "_item_index": 0}}], False)
    jobs._remember_guard(job_id, spec, store.get_job(job_id)["items"])
    sent = []
    original = TikTokAPI.campaign_create

    def campaign_create(self, body):
        _minimums(store, 5_000_000)
        jobs._guarded_enable(A, "campaign", "c-late", "", self)
        return original(self, body)

    monkeypatch.setattr(TikTokAPI, "campaign_create", campaign_create)
    monkeypatch.setattr(TikTokAPI, "adgroup_create", lambda self, body: sent.append("adgroup") or {"adgroup_id": "g"})
    monkeypatch.setattr(TikTokAPI, "ad_create", lambda self, body: sent.append("ad") or {"ad_id": "a"})
    jobs.run_inline(job_id, confirmed=True)
    assert sent == []
    item = store.get_job(job_id)["items"][0]
    assert item["status"] == "failed"
    assert "cảnh báo" in (item.get("error") or "").lower() or "Budget Guard" in (item.get("error") or "")


def test_c2_two_jobs_keep_their_own_context(app, monkeypatch):
    """Hai thread tạo song song. Mỗi lần create bị chặn theo đúng job của thread đó, không theo runner chung."""
    import threading

    store = app.extensions["adflow"]["store"]
    jobs = app.extensions["adflow"]["jobs"]
    barrier = threading.Barrier(2)
    errors = []

    def launch(name, budget):
        try:
            spec = _spec(name)
            spec["adgroup"]["budget"] = budget
            spec["campaign"]["budget_optimize_on"] = False
            job_id = store.create_job(name, spec, [{"advertiser_id": A, "overrides": {"budget": str(budget), "_item_index": 0}}], False)
            jobs._remember_guard(job_id, spec, store.get_job(job_id)["items"])
            barrier.wait(5)
            jobs.run_inline(job_id, confirmed=True)
            item = store.get_job(job_id)["items"][0]
            errors.append((name, item.get("status"), item.get("error") or ""))
        except Exception as exc:
            errors.append((name, "exc", str(exc)))

    monkeypatch.setattr(
        TikTokAPI,
        "campaign_create",
        lambda self, body: (_ for _ in ()).throw(AssertionError("không được tạo khi cảnh báo chưa được xác nhận")),
    )
    store.set_setting(
        "budget_minimums",
        json.dumps({
            "campaign_daily": {"USD": 50, "GBP": 50, "EUR": 50, "VND": 500_000},
            "adgroup_daily": {"USD": 20, "GBP": 20, "EUR": 20, "VND": 200_000},
        }),
    )
    # 200_000 là warn (dưới mức chiến dịch nếu CBO, còn nhóm thì bằng sàn). Ép warn bằng mức tối thiểu nhóm.
    store.set_setting(
        "budget_minimums",
        json.dumps({
            "campaign_daily": {"USD": 50, "GBP": 50, "EUR": 50, "VND": 500_000},
            "adgroup_daily": {"USD": 20, "GBP": 20, "EUR": 20, "VND": 2_000_000},
        }),
    )
    threads = [
        threading.Thread(target=launch, args=("C2A", 1_000_000)),
        threading.Thread(target=launch, args=("C2B", 1_100_000)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert len(errors) == 2
    assert all(status == "failed" for _name, status, _err in errors)
    assert all("Budget Guard" in err or "cảnh báo" in err.lower() or "lượt" in err.lower() for _name, _status, err in errors)


def test_q1_budget_partial_marks_every_id_ambiguous_and_gets(app, monkeypatch):
    from bulkedit import _send_chunk

    store, api = _api(app)
    gets = []
    original = api.campaign_get

    def campaign_get(advertiser_id):
        gets.append(advertiser_id)
        return original(advertiser_id)

    monkeypatch.setattr(api, "campaign_get", campaign_get)

    def boom(advertiser_id, campaign_id, budget):
        raise TikTokPartial("Partially successful", data={}, request_id="partial-budget")

    monkeypatch.setattr(api, "campaign_update", boom)
    outcome = _send_chunk(
        api,
        [{
            "advertiser_id": A,
            "level": "campaign",
            "object_id": "CMP-1",
            "field": "budget",
            "old": 1_000_000,
            "new": 1_100_000,
            "currency": "VND",
            "verdict": "ok",
            "reasons": [],
        }],
        store,
    )
    assert outcome["CMP-1"]["outcome"] == "ambiguous"
    assert "chưa xác nhận được" in outcome["CMP-1"]["tiktok_message"]
    assert gets


def test_q2_privileged_disable_reports_unconfirmed(app):
    import money_gateway

    store, api = _api(app)
    seed = money_gateway.open_test_seed()
    try:
        camp = api.campaign_create({"advertiser_id": A, "campaign_name": "Q2", "objective_type": "TRAFFIC", "operation_status": "ENABLE"})
    finally:
        money_gateway.close_test_seed(seed)
    money_gateway.suspend_seed()
    cid = camp["campaign_id"]
    mock_tiktok.set_status_partial([])
    try:
        note = app.extensions["adflow"]["jobs"].runner._disable_one(api, A, "campaign", cid, "", privileged=True)
    finally:
        mock_tiktok.set_status_partial(None)
    assert note
    assert f"chưa tắt được {cid}" in note


def test_q3_missing_account_is_not_treated_as_vnd(app):
    from guard import load_guard, verdicts_for_launch

    store = app.extensions["adflow"]["store"]
    spec = _spec("Q3")
    spec["adgroup"]["budget"] = 1_000_000
    verdicts = verdicts_for_launch(store, spec, [{"advertiser_id": "khong-co-trong-so", "overrides": {"budget": "1000000"}}])
    assert verdicts[0].status == "block"
    assert "Chưa đọc được tiền tệ của tài khoản khong-co-trong-so" in verdicts[0].reasons[0]
    assert load_guard(store) is not None


def test_q4_status_updates_and_stopall_are_enumerated():
    """Mọi *_status_update ngoài cổng đều đỏ, trừ _disable_raw. /stopall nằm trong danh sách cho phép."""
    status_names = {
        "campaign_status_update",
        "adgroup_status_update",
        "ad_status_update",
        "smart_plus_campaign_status_update",
        "smart_plus_adgroup_status_update",
        "smart_plus_ad_status_update",
    }
    privileged_ok = {"_set_operation", "_disable_all", "_disable_orphans"}
    status_hits = []
    emergency = []
    halt = []
    privileged = []

    class Walk(ast.NodeVisitor):
        def __init__(self):
            self.stack = []

        def visit_ClassDef(self, node):
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

        def visit_FunctionDef(self, node):
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Call(self, node):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else ""
            owner = self.stack[-1] if self.stack else ""
            if name in status_names and owner != "_disable_raw":
                status_hits.append(f"{owner} {name}")
            if name == "emergency_stop" and owner != "_stop_all":
                emergency.append(owner or "?")
            if name == "halt_disable" and owner != "_disable_one":
                halt.append(owner or "?")
            for kw in node.keywords:
                if kw.arg == "privileged" and isinstance(kw.value, ast.Constant) and kw.value.value is True and owner not in privileged_ok:
                    privileged.append(owner or "?")
            self.generic_visit(node)

    for path in ROOT.rglob("*.py"):
        if "tests" in path.parts or path.name.startswith("test_") or path.name in {"money_gateway.py", "tiktok_api.py", "mock_tiktok.py"}:
            continue
        Walk().visit(ast.parse(path.read_text(encoding="utf-8")))
    assert status_hits == []
    assert emergency == []
    assert halt == []
    assert privileged == []
    assert STOPALL_CALLERS["telegram_webhook"].startswith("Telegram /stopall")
    text = (ROOT / "app.py").read_text(encoding="utf-8")
    webhook = text.split("def telegram_webhook", 1)[1].split("\n    def ", 1)[0]
    assert '"/stopall"' in webhook or "'/stopall'" in webhook
    assert "_stop_all(" in webhook


def test_stopall_sends_disable_when_the_switch_is_off_and_writes_audit(client, app, monkeypatch):
    """/stopall khi công tắc tắt vẫn DISABLE mọi chiến dịch đang chạy, và ghi kết quả từng id."""
    import money_gateway

    monkeypatch.setenv("ADFLOW_TELEGRAM_SECRET", "hook-secret")
    monkeypatch.setenv("ADFLOW_TELEGRAM_CHAT_ID", "42")
    store = _live_off(app, monkeypatch)
    money_gateway.suspend_seed()
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token() or "mock-token", mode="mock")
    seed = money_gateway.open_test_seed()
    try:
        first = api.campaign_create({"advertiser_id": A, "campaign_name": "STOP-1", "objective_type": "TRAFFIC", "operation_status": "ENABLE"})
        second = api.campaign_create({"advertiser_id": A, "campaign_name": "STOP-2", "objective_type": "TRAFFIC", "operation_status": "ENABLE"})
    finally:
        money_gateway.close_test_seed(seed)
    money_gateway.suspend_seed()
    mock_tiktok.set_status_partial([first["campaign_id"]])
    before = len(mock_tiktok.status_calls())
    try:
        response = client.post(
            "/telegram/webhook",
            headers={"X-Telegram-Bot-Api-Secret-Token": "hook-secret"},
            json={"message": {"text": "/stopall", "chat": {"id": "42"}, "from": {"id": 7}}},
        )
    finally:
        mock_tiktok.set_status_partial(None)
    assert response.status_code == 200
    sent = [call for call in mock_tiktok.status_calls()[before:] if call.get("status") == "DISABLE"]
    sent_ids = {item for call in sent for item in call.get("ids") or []}
    assert first["campaign_id"] in sent_ids
    assert second["campaign_id"] in sent_ids
    rows = store.list_changes(limit=20)
    telegram = [row for row in rows if row.get("source") == "telegram"]
    assert {row.get("object_id") for row in telegram} >= {first["campaign_id"], second["campaign_id"]}
    assert all(row.get("advertiser_id") == A for row in telegram)
    assert all("7" in (row.get("actor") or "") and "42" in (row.get("actor") or "") for row in telegram)
    by_id = {row.get("object_id"): row for row in telegram}
    assert "chưa tắt được" in (by_id[second["campaign_id"]].get("tiktok_message") or "")
    other = client.post(
        "/telegram/webhook",
        headers={"X-Telegram-Bot-Api-Secret-Token": "hook-secret"},
        json={"callback_query": {"data": "approve:1", "from": {"id": 7}, "message": {"chat": {"id": "42"}}}},
    )
    assert other.status_code == 200
    assert len(mock_tiktok.status_calls()) == before + len(sent)
    bind_runtime_config(app.extensions["adflow"]["config"])


def test_other_automatic_disables_stay_blocked_when_the_switch_is_off(app, monkeypatch):
    import money_gateway
    from app import _execute, _pause_campaigns, _resolve_action

    store = _live_off(app, monkeypatch)
    money_gateway.suspend_seed()
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token() or "mock-token", mode="mock")
    sent = []
    monkeypatch.setattr(TikTokAPI, "campaign_status_update", lambda self, advertiser_id, ids, status: sent.append(status) or {})
    monkeypatch.setattr(TikTokAPI, "campaign_get", lambda self, advertiser_id: {"list": [{"campaign_id": "c-live", "operation_status": "ENABLE"}], "page_info": {"total_page": 1}})
    assert _pause_campaigns(api, A, [{"campaign_id": "c-live"}], store) 
    assert _execute(api, A, {"action": "pause_campaign"}, 0, store, actor="scheduler")
    action_id = store.add_action({
        "advertiser_id": A,
        "status": "pending",
        "mode": "ask",
        "summary": "tắt",
        "payload": {"action": "pause_campaign", "percent": 0},
    })
    _resolve_action(store, lambda: api, action_id, approved=True, actor="telegram:9")
    assert sent == []
    bind_runtime_config(app.extensions["adflow"]["config"])
