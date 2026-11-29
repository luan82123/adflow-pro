"""Bản Mac: HTTPS phải có bộ chứng chỉ (certifi), Windows/Linux không đổi gì."""

from __future__ import annotations

import os

import desktop


def test_mac_sets_ssl_cert_file(monkeypatch):
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.setattr(desktop.sys, "platform", "darwin")
    path = desktop.ensure_ca_bundle()
    assert path and os.path.isfile(path)
    assert os.environ["SSL_CERT_FILE"] == path


def test_mac_keeps_existing_ssl_cert_file(monkeypatch):
    monkeypatch.setenv("SSL_CERT_FILE", "/tmp/custom.pem")
    monkeypatch.setattr(desktop.sys, "platform", "darwin")
    assert desktop.ensure_ca_bundle() == ""
    assert os.environ["SSL_CERT_FILE"] == "/tmp/custom.pem"


def test_windows_untouched(monkeypatch):
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.setattr(desktop.sys, "platform", "win32")
    assert desktop.ensure_ca_bundle() == ""
    assert "SSL_CERT_FILE" not in os.environ
