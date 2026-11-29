"""29/11 (báo lỗi #2, 245 TKQC): trang ghép TKQC chờ 80–170 giây rồi lỗi «database or disk is full».
Đọc lại kênh/pixel chỉ cho TK chưa đọc gần đây, có giới hạn số TK; lỗi ghi máy không làm hỏng trang."""
import sqlite3

from tests.test_v2_autofix import _csrf, _draft


def _count(monkeypatch, name):
    from tiktok_api import TikTokAPI

    calls = []
    real = getattr(TikTokAPI, name)
    monkeypatch.setattr(TikTokAPI, name, lambda self, adv, *a, **k: calls.append(adv) or real(self, adv, *a, **k))
    return calls


def _select(client, app, advs):
    _draft(app, objective="TRAFFIC")
    token = _csrf(client)
    with client.session_transaction() as sess:
        sess["wizard_draft_id"] = "fix"
        sess["selected"] = advs
        sess["csrf"] = token


def test_second_open_does_not_reread_channels(client, app, monkeypatch):
    advs = [row["advertiser_id"] for row in app.extensions["adflow"]["store"].list_accounts()]
    _select(client, app, advs)
    calls = _count(monkeypatch, "identity_get")
    assert client.get("/bulk-mapping").status_code == 200
    first = len(calls)
    assert 0 < first <= 40
    assert client.get("/bulk-mapping").status_code == 200
    assert len(calls) == first  # vừa đọc xong: không gọi TikTok lại


def test_many_accounts_capped(client, app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    base = store.list_accounts()[0]
    extra = [{**base, "advertiser_id": f"72999{i:014d}", "name": f"TK {i}"} for i in range(60)]
    store.replace_accounts(store.list_accounts() + extra)
    advs = [row["advertiser_id"] for row in store.list_accounts()]
    _select(client, app, advs)
    calls = _count(monkeypatch, "identity_get")
    assert client.get("/bulk-mapping").status_code == 200
    assert len(calls) <= 40


def test_disk_full_keeps_page_working(client, app, monkeypatch):
    store = app.extensions["adflow"]["store"]
    advs = [row["advertiser_id"] for row in store.list_accounts()]
    _select(client, app, advs)

    def full(rows):
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(store, "replace_identities", full)
    resp = client.get("/bulk-mapping")
    assert resp.status_code == 200
    assert "Ổ đĩa máy tính gần đầy" in resp.get_data(as_text=True)
