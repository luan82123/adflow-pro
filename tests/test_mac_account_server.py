"""Bản Mac dùng máy chủ tài khoản riêng; Windows (V3) giữ nguyên."""
import appconfig


def test_mac_build_uses_its_own_account_server(monkeypatch):
    monkeypatch.setattr(appconfig.sys, "frozen", True, raising=False)
    monkeypatch.setattr(appconfig.sys, "platform", "darwin")
    assert appconfig.account_url() == "https://adflow-account-mac.adflowpro.workers.dev"
    monkeypatch.setattr(appconfig.sys, "platform", "win32")
    assert appconfig.account_url() == "https://adflow-account-v3.adflowpro.workers.dev"
