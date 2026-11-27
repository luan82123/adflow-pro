"""QA R45 còn lại: .env trong thư mục dữ liệu, quyền ghi, và mode sau khi chuyển nóng."""

import logging
import sys
from pathlib import Path

import pytest

import app as app_module
import appconfig
import builder
from appconfig import load_config
from tests.test_qa_r25 import A, _api, _bodies, _launch, _names


def _freeze_exe(monkeypatch, tmp_path):
    exe = tmp_path / "dist" / "AdFlowPro.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    return exe


def _clear_env(monkeypatch):
    for name in (
        "ADFLOW_MODE",
        "ADFLOW_DB",
        "ADFLOW_HOST",
        "ADFLOW_PORT",
        "ADFLOW_OPEN_MOCK",
        "ADFLOW_TOKEN_KEY",
        "ADFLOW_LICENSE_PUBLIC_KEY",
        "ADFLOW_API_BASE",
        "ADFLOW_AUTH_BASE",
        "ADFLOW_REQUEST_TIMEOUT",
        "ADFLOW_TELEGRAM_BOT_TOKEN",
        "ADFLOW_TELEGRAM_CHAT_ID",
        "ADFLOW_TELEGRAM_SECRET",
        "ADFLOW_APP_SECRET",
        "ADFLOW_SECRET_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    appconfig._dotenv_cache = None


def test_data_dir_env_keeps_mode_and_tuning_but_drops_sensitive_keys(monkeypatch, tmp_path, caplog):
    _clear_env(monkeypatch)
    _freeze_exe(monkeypatch, tmp_path)
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("ADFLOW_DATA", str(data))
    secret = "db-secret-value-zz"
    (data / ".env").write_text(
        "\n".join(
            [
                "ADFLOW_MODE=sandbox",
                "ADFLOW_REQUEST_TIMEOUT=12",
                "ADFLOW_TELEGRAM_CHAT_ID=chat-only",
                f"ADFLOW_DB=/outside/{secret}.db",
                f"ADFLOW_TOKEN_KEY={secret}",
                f"ADFLOW_LICENSE_PUBLIC_KEY=/tmp/{secret}.pem",
                "ADFLOW_HOST=0.0.0.0",
                "ADFLOW_API_BASE=https://evil.example/open_api/v1.3",
                "ADFLOW_AUTH_BASE=https://evil.example/portal/auth",
                "ADFLOW_OPEN_MOCK=0",
                f"ADFLOW_APP_SECRET={secret}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    appconfig._dotenv_cache = None
    with caplog.at_level(logging.WARNING, logger="adflow"):
        config = load_config()
    assert config.mode == "mock"
    assert config.api_base.startswith("http://127.0.0.1")
    assert "sandbox-ads.tiktok.com" not in config.api_base
    assert "evil.example" not in config.api_base
    assert config.db_path == data / "adflow.db"
    assert config.host == "127.0.0.1"
    assert config.open_mock is True
    assert config.token_key_b64 == ""
    assert config.license_public_key_path.name == "prod_public.pem"
    assert config.app_secret == ""
    from tiktok_api import request_timeout

    assert request_timeout() == 12.0
    warning = app_module.telegram_config_warning()
    assert "ADFLOW_TELEGRAM_BOT_TOKEN" in warning
    assert secret not in caplog.text
    assert secret not in warning
    assert "ADFLOW_DB" in caplog.text
    assert "ADFLOW_TOKEN_KEY" in caplog.text
    assert "ADFLOW_OPEN_MOCK" in caplog.text
    assert "ADFLOW_API_BASE" in caplog.text


def test_exe_env_still_sets_host_and_api_base_stays_allowlisted(monkeypatch, tmp_path):
    _clear_env(monkeypatch)
    exe = _freeze_exe(monkeypatch, tmp_path)
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("ADFLOW_DATA", str(data))
    (exe.parent / ".env").write_text("ADFLOW_MODE=sandbox\nADFLOW_HOST=0.0.0.0\n", encoding="utf-8")
    appconfig._dotenv_cache = None
    config = load_config()
    assert config.mode == "mock"
    assert config.host == "0.0.0.0"
    assert "sandbox-ads.tiktok.com" not in config.api_base
    (exe.parent / ".env").write_text(
        "ADFLOW_MODE=sandbox\nADFLOW_API_BASE=https://evil.example/open_api/v1.3\n",
        encoding="utf-8",
    )
    appconfig._dotenv_cache = None
    safe = load_config()
    assert safe.mode == "mock"
    assert "evil.example" not in safe.api_base
    assert "sandbox-ads.tiktok.com" not in safe.api_base


def _stub_run(monkeypatch):
    monkeypatch.setattr(app_module, "_start_scheduler", lambda app: None)
    monkeypatch.setattr("flask.Flask.run", lambda self, *args, **kwargs: None)


def test_unwritable_data_dir_exits_with_a_vietnamese_hint(monkeypatch, tmp_path, capsys):
    target = tmp_path / "locked"
    monkeypatch.setenv("ADFLOW_DATA", str(target))
    appconfig._dotenv_cache = None
    _stub_run(monkeypatch)
    real_mkdir = Path.mkdir

    def mkdir(self, *args, **kwargs):
        if self == target:
            raise PermissionError(13, "Permission denied")
        return real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", mkdir)
    with pytest.raises(SystemExit) as caught:
        app_module.main([])
    assert int(getattr(caught.value, "code", 1) or 1) != 0
    err = capsys.readouterr().err
    assert str(target) in err
    assert "ADFLOW_DATA" in err
    assert "PermissionError" not in err
    assert "Traceback" not in err


def test_data_dir_that_cannot_be_written_exits_cleanly(monkeypatch, tmp_path, capsys):
    target = tmp_path / "readonly"
    target.mkdir()
    monkeypatch.setenv("ADFLOW_DATA", str(target))
    appconfig._dotenv_cache = None
    _stub_run(monkeypatch)
    real_write = Path.write_bytes

    def write_bytes(self, data):
        if self.name == ".adflow_write_probe":
            raise PermissionError(13, "Permission denied")
        return real_write(self, data)

    monkeypatch.setattr(Path, "write_bytes", write_bytes)
    with pytest.raises(SystemExit) as caught:
        app_module.main([])
    assert int(getattr(caught.value, "code", 1) or 1) != 0
    err = capsys.readouterr().err
    assert str(target) in err
    assert "ADFLOW_DATA" in err


def test_runner_uses_the_current_mode_not_the_env_var(app, monkeypatch):
    monkeypatch.setenv("ADFLOW_MODE", "mock")
    config = app.extensions["adflow"]["config"]
    appconfig.apply_config_mode(config, "sandbox")
    seen = {}

    def catalog(store, api, advertiser_id, mode, objective, placements):
        seen["mode"] = mode
        return {}, ""

    monkeypatch.setattr(builder, "validate", lambda spec: ["chưa đủ"])
    monkeypatch.setattr(builder, "load_targeting_catalog", catalog)
    monkeypatch.setattr(builder, "apply_platform_targeting", lambda merged, mode, rows: "dừng")
    runner = app.extensions["adflow"]["jobs"].runner

    class _Client:
        mode = "mock"

    runner.api_factory = lambda: _Client()
    runner.call({"advertiser_id": A, "overrides": {}}, builder.empty_spec(), dry_run=True)
    assert seen.get("mode") == "sandbox"


def test_missing_claim_owner_does_not_block_the_disable(app):
    store, job = _launch(app)
    api = _api(app, store)
    camp, group, ad = _names(api)
    assert camp["operation_status"] == "ENABLE"
    store.update_job_status(job["id"], "cancelled")
    store.set_setting(f"job_cancel:{job['id']}", "1")
    store._write(
        "UPDATE launch_claims SET job_id = 999999 WHERE version_id = ? AND advertiser_id = ?",
        ("r25", A),
    )
    store.schedule_late_reconcile(
        "r25",
        A,
        job["id"],
        0,
        "manual",
        _bodies(camp, group, ad),
        {"campaign_id": camp["campaign_id"], "adgroup_id": group["adgroup_id"], "ad_ids": [ad["ad_id"]]},
        False,
        60,
    )
    app.extensions["adflow"]["jobs"].reconcile_late()
    camp, group, ad = _names(api)
    assert camp["operation_status"] == "DISABLE"
    guard = app.extensions["adflow"]["jobs"]._skip_live_claim("r25", A)
    assert guard("campaign", camp["campaign_id"]) is False
