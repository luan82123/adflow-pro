"""Một cổng cho mọi ghi TikTok có thể tăng chi tiêu. Các test này phải đỏ khi đường gửi bỏ cổng."""

import ast
from pathlib import Path

import pytest

from appconfig import bind_runtime_config
from tests.test_qa_r18 import _csrf, _spec
from tiktok_api import TikTokAPI

ROOT = Path(__file__).resolve().parents[1]
A = "7200000000000002001"

MONEY_ATTRS = {
    "campaign_create",
    "adgroup_create",
    "ad_create",
    "gmv_max_campaign_create",
    "adgroup_rf_create",
    "smart_plus_campaign_create",
    "smart_plus_adgroup_create",
    "smart_plus_ad_create",
    "adgroup_budget_update",
    "adgroup_scheduled_budget_update",
    "adgroup_budgets_update",
    "campaign_update",
}
STATUS_ATTRS = {
    "campaign_status_update",
    "adgroup_status_update",
    "ad_status_update",
    "smart_plus_campaign_status_update",
    "smart_plus_adgroup_status_update",
    "smart_plus_ad_status_update",
}
SPEND_NEUTRAL = {"DISABLE", "DELETE", "DELETED"}
SCAN_SKIP = {"tests", "money_gateway.py", "tiktok_api.py", "mock_tiktok.py", "__pycache__"}

# Route không gửi chi tiêu. Một dòng lý do. Route mới không có trong đây và không bị cổng chặn thì test đỏ.
ROUTE_ALLOW = {
    "catalog_sync_api": "đọc trạng thái đồng bộ nền, không đụng tiền",
    "support_report": "gửi nhật ký báo lỗi cho người bán, không đụng tiền",
    "login": "đăng nhập nội bộ",
    "logout": "xoá phiên",
    "sync": "đọc danh sách tài khoản",
    "accounts_sync": "đọc danh sách tài khoản",
    "select_accounts": "chọn tài khoản trên máy",
    "wizard": "lưu mẫu, chưa gửi TikTok",
    "template_edit": "lưu mẫu nội bộ",
    "share_pixel": "chia sẻ pixel, không đổi ngân sách",
    "pixels_reload": "đọc Pixel từ TikTok, không ghi gì lên TikTok",
    "desktop_auth_url": "tạo link đăng nhập TikTok cho bản desktop, không ghi gì lên TikTok",
    "license_account_refresh": "lấy lại license từ tài khoản AdFlow, không ghi gì lên TikTok",
    "license_account_logout": "quên tài khoản AdFlow trên máy, không ghi gì lên TikTok",
    "dry_run_api": "chỉ kiểm tra payload",
    "bulk_prepare": "chọn tài khoản cho lượt sau",
    "job_resolve": "gỡ cờ trùng, không tạo thêm",
    "job_unstick": "gỡ cờ kẹt, không gọi TikTok",
    "job_cancel": "huỷ lượt, không bật chi tiêu",
    "delete_connection": "xoá kết nối nội bộ",
    "quit_app": "thoát tiến trình",
    "set_mode": "đổi chế độ",
    "settings": "lưu cài đặt",
    "bulk_edit_preview": "chỉ xem trước",
    "campaigns_refresh": "QL-31: đọc lại từ TikTok, không ghi",
    "campaigns_refresh_cancel": "QL-31: huỷ lượt đọc, không gọi TikTok",
    "accounts_status_refresh": "QL-32: chỉ đọc advertiser/info",
    "reports_columns": "QL-29: lưu cột hiển thị, không gọi TikTok",
    "sandbox_token": "lưu token sandbox",
    "manual_code": "dán mã OAuth",
    "license_page": "trang giấy phép",
    "license_activate": "kích hoạt giấy phép",
    "identities": "lưu danh tính đã đọc",
    "asset_invite": "mời thành viên BC",
    "asset_assign": "gán quyền BC",
    "pixel_link": "gắn pixel",
    "pixel_share": "chia sẻ pixel",
    "pixel_unlink": "gỡ pixel",
    "connection_refresh": "làm mới kết nối",
    "connection_refresh_all": "làm mới mọi kết nối",
    "connection_rename": "đổi tên kết nối",
    "connection_delete": "xoá kết nối",
    "export_csv": "xuất file",
    "accounts_import": "nhập CSV",
    "template_duplicate": "nhân bản mẫu trong DB, không tạo chiến dịch TikTok",
    "template_delete": "xoá mẫu nội bộ",
    "monitor_page": "lưu quy tắc giám sát",
    "monitor_approve": "duyệt hành động; lần gửi thật đi qua cổng",
    "monitor_reject": "từ chối hành động",
    "telegram_webhook": "nhận tin, không gọi TikTok",
    "creative_upload": "tải file media",
    "media_delete": "xoá file media",
    "onboarding": "bước chào",
    "onboarding_skip": "bỏ qua chào",
    "onboarding_admin": "đặt mật khẩu",
    "onboarding_connect_cancel": "huỷ kết nối onboarding",
    "broker_finish": "nhận token OAuth",
}


def _money_calls(tree: ast.AST, path: Path) -> list[str]:
    """Mọi *_status_update ngoài cổng đều là ghi tiền. Chỉ ItemRunner._disable_raw được gọi thẳng, và chỉ DISABLE."""
    found = []

    class Walk(ast.NodeVisitor):
        def __init__(self):
            self.stack = []

        def visit_FunctionDef(self, node):
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_ClassDef(self, node):
            self.stack.append(node.name)
            self.generic_visit(node)
            self.stack.pop()

        def visit_Call(self, node):
            if isinstance(node.func, ast.Attribute):
                name = node.func.attr
                owner = self.stack[-1] if self.stack else ""
                if name in MONEY_ATTRS:
                    found.append(f"{path}:{node.lineno} {name}")
                elif name in STATUS_ATTRS and owner != "_disable_raw":
                    found.append(f"{path}:{node.lineno} {owner} {name}")
            self.generic_visit(node)

    Walk().visit(tree)
    return found


def test_money_writes_are_only_called_from_the_gateway():
    violations = []
    for path in ROOT.rglob("*.py"):
        if any(part in SCAN_SKIP or part.startswith("test_") for part in path.parts):
            continue
        if path.name in SCAN_SKIP:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        violations.extend(_money_calls(tree, path.relative_to(ROOT)))
    assert violations == []


def test_client_refuses_a_money_write_outside_the_gateway(app):
    try:
        import money_gateway

        money_gateway.suspend_seed()
    except ImportError:
        pass
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, "mock-token", mode="mock")
    with pytest.raises(Exception) as caught:
        api.campaign_create({"advertiser_id": A, "campaign_name": "OUTSIDE", "objective_type": "TRAFFIC"})
    text = f"{type(caught.value).__name__} {caught.value}"
    assert "Gateway" in text or "cổng" in text.lower()


def _live(app, on: str):
    config = app.extensions["adflow"]["config"]
    config.mode = "live"
    app.extensions["adflow"]["store"].set_setting("allow_live_bulk_writes", on)
    bind_runtime_config(config)


def _record(monkeypatch):
    hits = []
    original = TikTokAPI._request

    def wrapped(self, method, path, **kwargs):
        body = kwargs.get("body") or {}
        status = str(body.get("operation_status") or "").upper()
        money = path.endswith("/create/") or path.endswith("/budget/update/") or path.endswith("/campaign/update/")
        if path.endswith("/status/update/") and status not in SPEND_NEUTRAL:
            money = True
        if money:
            hits.append(path)
        return original(self, method, path, **kwargs)

    monkeypatch.setattr(TikTokAPI, "_request", wrapped)
    return hits


def test_routes_send_no_money_when_the_switch_is_off_or_a_warn_is_unconfirmed(app, client, monkeypatch):
    try:
        import money_gateway

        money_gateway.suspend_seed()
    except ImportError:
        pass
    hits = _record(monkeypatch)
    token = _csrf(client)
    rules = [rule for rule in app.url_map.iter_rules() if rule.methods & {"POST", "PUT", "PATCH", "DELETE"}]
    for on in ("0", "1"):
        _live(app, on)
        for rule in rules:
            if rule.endpoint in ROUTE_ALLOW:
                continue
            path = rule.rule
            for name in ("jid", "tid", "cid", "action_id", "mid"):
                path = path.replace(f"<int:{name}>", "1")
            if "<" in path:
                pytest.fail(f"route chưa điền tham số: {rule.rule}")
            client.post(path, data={"csrf": token, "budget_7200000000000002001": "200000", "enabled": A, "guard_confirm": "0"})
    assert hits == []


def test_switch_off_between_creates_in_one_run_sends_nothing_further(app, monkeypatch):
    try:
        import money_gateway

        money_gateway.suspend_seed()
    except ImportError:
        pass
    store = app.extensions["adflow"]["store"]
    jobs = app.extensions["adflow"]["jobs"]
    _live(app, "1")
    spec = _spec("GW-MID")
    spec["campaign"]["budget"] = 1_000_000
    spec["campaign"]["budget_optimize_on"] = True
    spec["adgroup"]["budget"] = 1_000_000
    job_id = store.create_job("GW-MID", spec, [{"advertiser_id": A, "overrides": {"budget": "1000000", "_item_index": 0}}], False)
    jobs._remember_guard(job_id, spec, store.get_job(job_id)["items"])
    groups = []
    original = TikTokAPI.campaign_create

    def campaign_create(self, body):
        store.set_setting("allow_live_bulk_writes", "0")
        return original(self, body)

    monkeypatch.setattr(TikTokAPI, "adgroup_create", lambda self, body: groups.append(body) or {"adgroup_id": "should-not"})
    monkeypatch.setattr(TikTokAPI, "campaign_create", campaign_create)
    jobs.run_inline(job_id, confirmed=True)
    assert groups == []


def test_cancel_between_items_sends_nothing_further(app, monkeypatch):
    try:
        import money_gateway

        money_gateway.suspend_seed()
    except ImportError:
        pass
    store = app.extensions["adflow"]["store"]
    jobs = app.extensions["adflow"]["jobs"]
    _live(app, "1")
    spec = _spec("GW-CAN")
    spec["campaign"]["budget"] = 1_000_000
    items = [
        {"advertiser_id": A, "overrides": {"budget": "1000000", "_item_index": 0}},
        {"advertiser_id": "7200000000000002003", "overrides": {"budget": "1000000", "_item_index": 1}},
    ]
    job_id = store.create_job("GW-CAN", spec, items, False)
    jobs._remember_guard(job_id, spec, store.get_job(job_id)["items"])
    creates = []
    original = TikTokAPI.campaign_create

    def campaign_create(self, body):
        creates.append(body.get("advertiser_id"))
        store.set_setting(f"job_cancel:{job_id}", "1")
        return original(self, body)

    monkeypatch.setattr(TikTokAPI, "campaign_create", campaign_create)
    jobs.run_inline(job_id, confirmed=True)
    assert creates == [A]


def test_confirmed_warn_still_sends_and_halt_disable_works_switch_off(app, monkeypatch):
    try:
        import money_gateway

        money_gateway.suspend_seed()
    except ImportError:
        pass
    store = app.extensions["adflow"]["store"]
    jobs = app.extensions["adflow"]["jobs"]
    _live(app, "1")
    spec = _spec("GW-OK")
    spec["campaign"]["budget"] = 200_000
    spec["campaign"]["budget_optimize_on"] = True
    job_id = store.create_job("GW-OK", spec, [{"advertiser_id": A, "overrides": {"budget": "200000", "_item_index": 0}}], False)
    jobs._remember_guard(job_id, spec, store.get_job(job_id)["items"])
    sent = []
    monkeypatch.setattr(TikTokAPI, "campaign_create", lambda self, body: sent.append("campaign") or {"campaign_id": "c-ok"})
    monkeypatch.setattr(TikTokAPI, "adgroup_create", lambda self, body: sent.append("adgroup") or {"adgroup_id": "g-ok"})
    monkeypatch.setattr(TikTokAPI, "ad_create", lambda self, body: sent.append("ad") or {"ad_id": "a-ok"})
    jobs.run_inline(job_id, confirmed=True)
    assert "campaign" in sent
    _live(app, "0")
    disabled = []
    monkeypatch.setattr(
        TikTokAPI,
        "campaign_status_update",
        lambda self, advertiser_id, ids, status: disabled.append(status) or {"list": []},
    )
    from app import _pause_campaigns

    notes = _pause_campaigns(TikTokAPI("http://127.0.0.1", "t", mode="mock"), A, [{"campaign_id": "c-ok"}], store)
    assert disabled == []
    assert notes and "tài khoản thật" in notes[0]


# Chỉ hai ngoại lệ này được ghi TikTok khi công tắc tắt.
# emergency_stop gồm nút «Dừng tất cả» và Telegram /stopall. Lệnh Telegram khác không nằm trong danh sách.
NAMED_ALLOW = {
    "emergency_stop": "Người bấm «Dừng tất cả», hoặc Telegram /stopall.",
    "halt_disable": "Tắt object của chính lượt đang chạy khi lượt đó bị huỷ.",
}
STOPALL_CALLERS = ("app.telegram_webhook /stopall", "app._stop_all")


def test_switch_off_blocks_automated_pause_and_names_the_two_exceptions(app, monkeypatch):
    import money_gateway
    from app import _pause_campaigns, _stop_all

    assert set(NAMED_ALLOW) == {"emergency_stop", "halt_disable"}
    assert "/stopall" in NAMED_ALLOW["emergency_stop"]
    assert STOPALL_CALLERS == ("app.telegram_webhook /stopall", "app._stop_all")
    webhook = (ROOT / "app.py").read_text(encoding="utf-8").split("def telegram_webhook", 1)[1].split("\n    def ", 1)[0]
    assert '"/stopall"' in webhook or "'/stopall'" in webhook
    assert "_stop_all(" in webhook
    store = app.extensions["adflow"]["store"]
    _live(app, "0")
    money_gateway.suspend_seed()
    api = TikTokAPI(app.extensions["adflow"]["config"].api_base, store.read_token() or "mock-token", mode="mock")
    sent = []
    monkeypatch.setattr(TikTokAPI, "campaign_status_update", lambda self, advertiser_id, ids, status: sent.append((status, list(ids))) or {})
    monkeypatch.setattr(TikTokAPI, "campaign_get", lambda self, advertiser_id: {"list": [{"campaign_id": "c-live", "operation_status": "ENABLE"}]})
    notes = _pause_campaigns(api, A, [{"campaign_id": "c-live"}], store)
    assert sent == []
    assert any("tài khoản thật" in note for note in notes)
    from app import _execute

    paused = _execute(api, A, {"action": "pause_campaign"}, 0, store, actor="scheduler")
    assert sent == []
    assert "tài khoản thật" in paused
    _stop_all(lambda: api, store)
    assert ("DISABLE", ["c-live"]) in sent
    assert any(row["action"] == "emergency_stop" for row in store.recent_audit())
    sent.clear()
    app.extensions["adflow"]["jobs"].runner._disable_one(api, A, "campaign", "c-live", "", privileged=True)
    assert ("DISABLE", ["c-live"]) in sent
    assert any(row["action"] == "halt_disable" for row in store.recent_audit())


def test_a_new_warn_after_preview_is_not_sent(app):
    import json

    from bulkedit import execute_plan
    from writeplan import prepare

    store = app.extensions["adflow"]["store"]
    plan = prepare(
        store,
        "bulk_edit",
        [{"advertiser_id": A, "level": "campaign", "object_id": "CAM1100", "field": "budget", "old": 1_000_000, "new": 1_100_000, "currency": "VND", "budget_mode": "BUDGET_MODE_DAY"}],
        "admin@adflow.local",
    )
    store.set_setting(
        "budget_minimums",
        json.dumps({"campaign_daily": {"USD": 50, "GBP": 50, "EUR": 50, "VND": 2_000_000}, "adgroup_daily": {"USD": 20, "GBP": 20, "EUR": 20, "VND": 200_000}}),
    )
    calls = []

    class Api:
        def campaign_get(self, advertiser_id):
            return {"list": [{"campaign_id": "CAM1100", "budget": 1_000_000, "budget_mode": "BUDGET_MODE_DAY"}]}

        def campaign_update(self, advertiser_id, object_id, budget):
            calls.append(object_id)
            return {}

    _kind, _base, status = execute_plan(
        store,
        Api(),
        {"plan_id": plan["plan_id"], "digest": plan["digest"], "second_confirm": "0"},
        "admin@adflow.local",
    )
    assert status != 302
    assert calls == []
    assert store.get_plan(plan["plan_id"])["used_at"] in (None, "")
    again = execute_plan(
        store,
        Api(),
        {"plan_id": plan["plan_id"], "digest": plan["digest"], "second_confirm": "1"},
        "admin@adflow.local",
    )
    assert again[2] != 302
    assert calls == []
