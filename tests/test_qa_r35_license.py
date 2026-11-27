"""R35: khoá nhúng là khoá sản xuất. Sandbox/Live không nhận khoá khác. Mock vẫn nhận demo ký bằng khoá dev."""

import logging
import re
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

import app as app_module
from appconfig import load_config
from license import EMBEDDED_PUBLIC_KEY_PEM, check_license, embedded_public_key, issue_token, load_public_key

ROOT = Path(__file__).resolve().parents[1]
PROD_PEM = """-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAYyYFd8PkAvulHFbfi69mF5pCewVHdAKTRy2HrsUy/0E=
-----END PUBLIC KEY-----"""


def _mode_app(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("ADFLOW_MODE", mode)
    monkeypatch.setenv("ADFLOW_DATA", str(tmp_path))
    monkeypatch.setenv("ADFLOW_DB", str(tmp_path / "adflow.db"))
    monkeypatch.setenv("ADFLOW_OPEN_MOCK", "0")
    monkeypatch.setenv("ADFLOW_HOST", "127.0.0.1")
    monkeypatch.setenv("ADFLOW_ADMIN_PASSWORD", "LivePass@123")
    monkeypatch.delenv("ADFLOW_API_BASE", raising=False)
    monkeypatch.delenv("ADFLOW_AUTH_BASE", raising=False)
    application = app_module.create_app(load_config(), start_scheduler=False)
    application.config["TESTING"] = True
    return application


def _login(client):
    client.get("/login")
    with client.session_transaction() as sess:
        token = sess["csrf"]
    client.post("/login", data={"csrf": token, "email": "admin@adflow.local", "password": "LivePass@123"})
    with client.session_transaction() as sess:
        return sess["csrf"]


def _activate(client, license_key):
    csrf = _login(client)
    page = client.post("/license/activate", data={"csrf": csrf, "license_key": license_key}, follow_redirects=True)
    return page.get_data(as_text=True)


def _fresh_token(installation_id: str) -> tuple[str, bytes]:
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    token = issue_token(
        private,
        {
            "v": 1,
            "customer": "QA",
            "tier": "ai",
            "features": ["oauth", "accounts", "monitor"],
            "max_ad_accounts": 0,
            "exp": 4102444800,
            "installation_id": installation_id,
            "note": "",
        },
    )
    return token, public


def test_embedded_key_matches_prod_file_bytes():
    file_bytes = (ROOT / "keys" / "prod_public.pem").read_bytes()
    assert EMBEDDED_PUBLIC_KEY_PEM.encode("utf-8") == file_bytes
    assert file_bytes == PROD_PEM.encode("utf-8")
    assert embedded_public_key().public_bytes_raw() == __import__("cryptography.hazmat.primitives.serialization", fromlist=["load_pem_public_key"]).load_pem_public_key(file_bytes).public_bytes_raw()


def test_spec_bundles_prod_and_dev_public_keys_but_no_private_key():
    spec = (ROOT / "AdFlow.spec").read_text(encoding="utf-8")
    assert '("keys/prod_public.pem", "keys")' in spec
    assert '("keys/dev_public.pem", "keys")' in spec
    assert '("keys/demo-ai.adflow", "keys")' in spec
    assert '("keys/demo-basic.adflow", "keys")' in spec
    lowered = spec.lower()
    assert "private.pem" not in lowered
    assert "begin private key" not in lowered


def test_fresh_test_key_is_rejected_in_sandbox_and_live(tmp_path, monkeypatch):
    for mode in ("sandbox", "live"):
        application = _mode_app(tmp_path / mode, monkeypatch, mode)
        store = application.extensions["adflow"]["store"]
        token, public_pem = _fresh_token(store.installation_id())
        key_path = tmp_path / mode / "attacker.pem"
        key_path.write_bytes(public_pem)
        monkeypatch.setenv("ADFLOW_LICENSE_PUBLIC_KEY", str(key_path))
        application = _mode_app(tmp_path / mode, monkeypatch, mode)
        store = application.extensions["adflow"]["store"]
        token, _public = _fresh_token(store.installation_id())
        assert application.extensions["adflow"]["public_key"].public_bytes_raw() == embedded_public_key().public_bytes_raw()
        text = _activate(application.test_client(), token)
        assert "Đã kích hoạt" not in text
        assert "Chữ ký giấy phép không hợp lệ." in text
        assert store.read_license_token() != token
        direct = check_license(token, embedded_public_key(), installation_id=store.installation_id(), require_installation_id=True)
        assert direct.valid is False


def test_dev_demo_license_is_rejected_in_sandbox_and_live(tmp_path, monkeypatch):
    demo = (ROOT / "keys" / "demo-ai.adflow").read_text(encoding="utf-8")
    for mode in ("sandbox", "live"):
        application = _mode_app(tmp_path / mode, monkeypatch, mode)
        text = _activate(application.test_client(), demo)
        assert "Đã kích hoạt" not in text
        assert "Chữ ký giấy phép không hợp lệ." in text
        assert application.extensions["adflow"]["store"].read_license_token() != demo.strip()


def _nav_locked(html: str, key: str) -> bool:
    match = re.search(rf'class="([^"]*)"[^>]*data-nav-key="{key}"', html)
    return bool(match and "is-locked" in match.group(1))


def test_mock_still_accepts_the_dev_demo_license(client, app):
    page = client.get("/accounts").get_data(as_text=True)
    assert _nav_locked(page, "accounts") is False
    assert _nav_locked(page, "monitor") is False
    app.extensions["adflow"]["store"].save_license((ROOT / "keys" / "demo-basic.adflow").read_text(encoding="utf-8"))
    basic = client.get("/accounts").get_data(as_text=True)
    assert _nav_locked(basic, "accounts") is False
    assert _nav_locked(basic, "templates") is True
    assert _nav_locked(basic, "monitor") is True


def test_malformed_public_key_file_returns_none(tmp_path, caplog):
    secret = "not-a-real-key-body"
    path = tmp_path / "bad.pem"
    path.write_text(f"-----BEGIN PUBLIC KEY-----\n{secret}\n-----END PUBLIC KEY-----\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="adflow"):
        loaded = load_public_key(path)
    assert loaded is None
    assert secret not in caplog.text
