"""QA R43: dữ liệu bản đóng gói không nằm trong thư mục giải nén, và chế độ chạy không bắt buộc biến môi trường."""

import logging
import sys
from pathlib import Path

import app as app_module
import appconfig
from appconfig import load_config


def _freeze(monkeypatch, tmp_path, *, platform: str):
    meipass = tmp_path / "mei"
    meipass.mkdir()
    exe = tmp_path / "dist" / "AdFlowPro.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.delenv("ADFLOW_DATA", raising=False)
    monkeypatch.delenv("ADFLOW_DB", raising=False)
    return meipass, exe


def test_frozen_windows_data_dir_is_localappdata(monkeypatch, tmp_path):
    meipass, _exe = _freeze(monkeypatch, tmp_path, platform="win32")
    local = tmp_path / "Local"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    config = load_config()
    expected = local / "AdFlowPro" / "data"
    assert config.data_dir == expected
    assert expected.is_dir()
    assert config.db_path == expected / "adflow.db"
    assert meipass not in config.data_dir.parents
    assert config.root == meipass
    assert appconfig.resource_root() == meipass
    assert config.license_public_key_path == meipass / "keys" / "prod_public.pem"
    assert config.demo_license_path == meipass / "keys" / "demo-ai.adflow"


def test_frozen_other_os_uses_local_share(monkeypatch, tmp_path):
    _freeze(monkeypatch, tmp_path, platform="linux")
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", lambda: home)
    config = load_config()
    assert config.data_dir == home / ".local" / "share" / "AdFlowPro" / "data"
    assert config.data_dir.is_dir()


def test_adflow_data_overrides_frozen_default(monkeypatch, tmp_path):
    _freeze(monkeypatch, tmp_path, platform="win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    custom = tmp_path / "custom-data"
    monkeypatch.setenv("ADFLOW_DATA", str(custom))
    config = load_config()
    assert config.data_dir == custom
    assert custom.is_dir()
    assert config.db_path == custom / "adflow.db"


def test_source_checkout_keeps_tree_data_dir(monkeypatch):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.delenv("ADFLOW_DATA", raising=False)
    monkeypatch.delenv("ADFLOW_DB", raising=False)
    config = load_config()
    tree = Path(__file__).resolve().parents[1] / "data"
    assert config.data_dir == tree
    assert config.root == tree.parent
    assert config.db_path == tree / "adflow.db"


def test_frozen_data_survives_a_new_app_instance(monkeypatch, tmp_path):
    meipass, _exe = _freeze(monkeypatch, tmp_path, platform="win32")
    local = tmp_path / "Local"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("ADFLOW_OPEN_MOCK", "0")
    monkeypatch.setenv("ADFLOW_ADMIN_PASSWORD", "LivePass@123")
    first = app_module.create_app(load_config(), start_scheduler=False)
    store = first.extensions["adflow"]["store"]
    marker = store.installation_id()
    store.set_setting("restart_marker", "kept")
    data_dir = first.extensions["adflow"]["config"].data_dir
    assert data_dir == local / "AdFlowPro" / "data"
    assert (data_dir / "adflow.db").is_file()
    assert (data_dir / "token.key").is_file()
    assert not list(meipass.rglob("adflow.db"))
    assert not list(meipass.rglob("token.key"))
    second = app_module.create_app(load_config(), start_scheduler=False)
    assert second.extensions["adflow"]["config"].data_dir == data_dir
    assert second.extensions["adflow"]["store"].installation_id() == marker
    assert second.extensions["adflow"]["store"].get_setting("restart_marker") == "kept"


def test_dotenv_next_to_exe_and_data_dir_respects_env_precedence(monkeypatch, tmp_path, caplog):
    _meipass, exe = _freeze(monkeypatch, tmp_path, platform="win32")
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("ADFLOW_DATA", str(data))
    monkeypatch.setenv("ADFLOW_MODE", "mock")
    monkeypatch.delenv("ADFLOW_APP_ID", raising=False)
    monkeypatch.delenv("ADFLOW_APP_SECRET", raising=False)
    monkeypatch.delenv("ADFLOW_HOST", raising=False)
    monkeypatch.delenv("ADFLOW_PORT", raising=False)
    monkeypatch.delenv("ADFLOW_REQUEST_TIMEOUT", raising=False)
    monkeypatch.delenv("ADFLOW_API_BASE", raising=False)
    monkeypatch.delenv("ADFLOW_AUTH_BASE", raising=False)
    secret = "exe-secret-should-not-be-logged"
    (exe.parent / ".env").write_text(
        "\n".join(
            [
                "ADFLOW_MODE=sandbox",
                "ADFLOW_APP_ID=from-exe",
                f"ADFLOW_APP_SECRET={secret}",
                "ADFLOW_PORT=18765",
            ]
        ),
        encoding="utf-8",
    )
    (data / ".env").write_text(
        "\n".join(
            [
                "ADFLOW_MODE=live",
                "ADFLOW_APP_ID=from-data",
                "ADFLOW_HOST=192.0.2.10",
                "ADFLOW_REQUEST_TIMEOUT=12",
                "ADFLOW_APP_SECRET=data-secret",
            ]
        ),
        encoding="utf-8",
    )
    with caplog.at_level(logging.DEBUG):
        config = load_config()
    assert config.mode == "mock"
    assert config.app_id == "from-exe"
    assert config.app_secret == secret
    assert config.host == "127.0.0.1"
    assert config.port == 18765
    from tiktok_api import request_timeout

    assert request_timeout() == 12.0
    assert secret not in caplog.text
    assert "data-secret" not in caplog.text
    assert "192.0.2.10" not in caplog.text
    assert "ADFLOW_HOST" in caplog.text
    monkeypatch.delenv("ADFLOW_MODE", raising=False)
    from_file = load_config()
    assert from_file.mode == "mock"
    assert "sandbox-ads.tiktok.com" not in from_file.api_base


def test_saved_mode_is_used_when_env_var_is_absent(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.delenv("ADFLOW_MODE", raising=False)
    monkeypatch.setenv("ADFLOW_DATA", str(tmp_path))
    monkeypatch.setenv("ADFLOW_DB", str(tmp_path / "adflow.db"))
    monkeypatch.setenv("ADFLOW_OPEN_MOCK", "0")
    monkeypatch.setenv("ADFLOW_ADMIN_PASSWORD", "LivePass@123")
    monkeypatch.delenv("ADFLOW_API_BASE", raising=False)
    monkeypatch.delenv("ADFLOW_AUTH_BASE", raising=False)
    first = app_module.create_app(load_config(), start_scheduler=False)
    assert first.extensions["adflow"]["config"].mode == "mock"
    first.extensions["adflow"]["store"].set_setting("preferred_mode", "sandbox")
    second = app_module.create_app(load_config(), start_scheduler=False)
    config = second.extensions["adflow"]["config"]
    assert config.mode == "sandbox"
    assert config.api_base.startswith("https://sandbox-ads.tiktok.com")
    assert config.auth_base.startswith("https://sandbox-ads.tiktok.com")
    monkeypatch.setenv("ADFLOW_MODE", "live")
    third = app_module.create_app(load_config(), start_scheduler=False)
    assert third.extensions["adflow"]["config"].mode == "live"
    assert third.extensions["adflow"]["config"].api_base.startswith("https://business-api.tiktok.com")
