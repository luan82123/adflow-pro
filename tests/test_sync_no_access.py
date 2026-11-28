"""Lỗi thật 28/11: BC 1018 TKQC, khách chỉ cấp quyền một phần → TikTok từ chối cả lô /advertiser/info,
toàn bộ TK hiện «?». Giờ đọc được TK đã cấp quyền, TK chưa cấp quyền ghi «Chưa cấp quyền»."""
import app as appmod
import accstatus
from tiktok_api import TikTokError


class FakeAPI:
    def __init__(self, allowed: set[str]):
        self.allowed = allowed
        self.calls = 0

    def advertiser_info(self, ids):
        self.calls += 1
        if any(adv not in self.allowed for adv in ids):
            raise TikTokError("No permission to operate advertiser", code=40001)
        return {"list": [{"advertiser_id": adv, "name": f"TK {adv}", "status": "STATUS_ENABLE", "currency": "USD", "balance": 5} for adv in ids]}


def _accounts(n):
    return {str(1000 + i): {"advertiser_id": str(1000 + i), "name": "", "status": "", "currency": "", "balance": 0} for i in range(n)}


def test_unauthorized_accounts_no_longer_blank_out_every_batch():
    accounts = _accounts(1018)
    allowed = {str(1000 + i) for i in range(0, 1018, 7)}  # ~146 TK đã cấp quyền, rải khắp các lô
    api = FakeAPI(allowed)
    warnings: list[str] = []
    checked: dict = {}
    batches, failures = appmod._fill_advertiser_info(api, accounts, set(), warnings, (), checked, [], authorized=set(allowed))
    assert failures == 0
    assert all(accounts[a]["status"] == "STATUS_ENABLE" and accounts[a]["currency"] == "USD" for a in allowed)
    blocked = [a for a in accounts if a not in allowed]
    assert all(accounts[a]["status"] == accstatus.NO_ACCESS_CODE for a in blocked)
    assert accstatus.label(accounts[blocked[0]]["status"]) == "Chưa cấp quyền"
    assert any("chưa cấp quyền" in w for w in warnings)
    assert api.calls <= 15  # TK đã cấp quyền đọc trước theo lô, không gọi từng TK


def test_without_token_list_it_splits_bad_batches_and_still_reads_the_rest():
    accounts = _accounts(200)
    allowed = {a for a in accounts if a not in {"1005", "1150"}}
    api = FakeAPI(allowed)
    warnings: list[str] = []
    appmod._fill_advertiser_info(api, accounts, set(), warnings, (), {}, [], authorized=None)
    assert accounts["1005"]["status"] == accstatus.NO_ACCESS_CODE
    assert accounts["1150"]["status"] == accstatus.NO_ACCESS_CODE
    assert sum(1 for a in accounts.values() if a["status"] == "STATUS_ENABLE") == 198
    assert api.calls < 40


def test_other_errors_still_reported_not_marked_no_access():
    accounts = _accounts(3)

    class Down:
        def advertiser_info(self, ids):
            raise TikTokError("Internal error", code=50000)

    warnings: list[str] = []
    unread: list = []
    batches, failures = appmod._fill_advertiser_info(Down(), accounts, set(), warnings, (), {}, unread)
    assert failures == 1 and len(unread) == 3
    assert all(row["status"] == "" for row in accounts.values())
