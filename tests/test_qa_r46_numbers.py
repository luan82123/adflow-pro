"""QA R46: số ADFLOW_* hỏng không được tắt chốt an toàn hay làm sập khởi động."""

import logging
import sys

import appconfig
from appconfig import env, load_config
from bulk import safety_wait
from tiktok_api import _qps_limit, late_margin, request_timeout


def _clear(monkeypatch):
    for name in (
        "ADFLOW_MODE",
        "ADFLOW_PORT",
        "ADFLOW_MOCK_PORT",
        "ADFLOW_QPS",
        "ADFLOW_INFLIGHT_GRACE",
        "ADFLOW_HEARTBEAT_STALE",
        "ADFLOW_IN_PROGRESS_WAIT",
        "ADFLOW_INFLIGHT_WAIT",
        "ADFLOW_REQUEST_TIMEOUT",
        "ADFLOW_LATE_MARGIN",
        "ADFLOW_STATUS_LAG",
    ):
        monkeypatch.delenv(name, raising=False)
    appconfig._dotenv_cache = None
    appconfig._number_notes.clear()
    appconfig.bind_runtime_config(None)


def test_data_dir_env_cannot_zero_the_safety_waits(monkeypatch, tmp_path, caplog):
    _clear(monkeypatch)
    exe = tmp_path / "dist" / "AdFlowPro.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("ADFLOW_DATA", str(data))
    (data / ".env").write_text(
        "ADFLOW_HEARTBEAT_STALE=0\nADFLOW_INFLIGHT_GRACE=0\nADFLOW_IN_PROGRESS_WAIT=0\nADFLOW_INFLIGHT_WAIT=0\n",
        encoding="utf-8",
    )
    appconfig._dotenv_cache = None
    with caplog.at_level(logging.WARNING, logger="adflow"):
        assert env("ADFLOW_HEARTBEAT_STALE", "") == ""
        assert env("ADFLOW_INFLIGHT_GRACE", "") == ""
        assert env("ADFLOW_IN_PROGRESS_WAIT", "") == ""
        assert env("ADFLOW_INFLIGHT_WAIT", "") == ""
    assert "ADFLOW_HEARTBEAT_STALE" in caplog.text
    assert "ADFLOW_INFLIGHT_GRACE" in caplog.text
    assert "=0" not in caplog.text


def test_live_clamps_safety_waits_and_mock_keeps_small_values(monkeypatch, caplog):
    _clear(monkeypatch)
    monkeypatch.setenv("ADFLOW_INFLIGHT_GRACE", "0")
    monkeypatch.setenv("ADFLOW_HEARTBEAT_STALE", "0.05")
    monkeypatch.setenv("ADFLOW_IN_PROGRESS_WAIT", "0")
    monkeypatch.setenv("ADFLOW_INFLIGHT_WAIT", "0")
    assert safety_wait("ADFLOW_INFLIGHT_GRACE", 8.0, "mock") == 0
    assert safety_wait("ADFLOW_HEARTBEAT_STALE", 3.0, "mock") == 0.05
    assert safety_wait("ADFLOW_IN_PROGRESS_WAIT", 10.0, "mock") == 0
    with caplog.at_level(logging.WARNING, logger="adflow"):
        assert safety_wait("ADFLOW_INFLIGHT_GRACE", 8.0, "live") == 8
        assert safety_wait("ADFLOW_HEARTBEAT_STALE", 3.0, "sandbox") == 3
        assert safety_wait("ADFLOW_IN_PROGRESS_WAIT", 10.0, "live") == 10
        assert safety_wait("ADFLOW_INFLIGHT_WAIT", 40.0, "live") == 40
    assert "0.05" not in caplog.text
    monkeypatch.setenv("ADFLOW_INFLIGHT_GRACE", "secret-value-should-not-log")
    appconfig._number_notes.clear()
    with caplog.at_level(logging.WARNING, logger="adflow"):
        assert safety_wait("ADFLOW_INFLIGHT_GRACE", 8.0, "live") == 8
    assert "secret-value-should-not-log" not in caplog.text


def test_app_live_mode_clamps_zero_grace(app, monkeypatch):
    monkeypatch.setenv("ADFLOW_INFLIGHT_GRACE", "0")
    monkeypatch.setenv("ADFLOW_HEARTBEAT_STALE", "0")
    monkeypatch.setenv("ADFLOW_IN_PROGRESS_WAIT", "0")
    app.extensions["adflow"]["config"].mode = "sandbox"
    jobs = app.extensions["adflow"]["jobs"]
    assert jobs._inflight_grace() == 8
    assert jobs._heartbeat_stale() == 3
    assert jobs._in_progress_wait() == 10
    app.extensions["adflow"]["config"].mode = "mock"
    assert jobs._inflight_grace() == 0
    assert jobs._heartbeat_stale() == 0
    assert jobs._in_progress_wait() == 0


def test_bad_qps_falls_back_to_the_mode_default(monkeypatch, caplog):
    _clear(monkeypatch)
    monkeypatch.setenv("ADFLOW_MODE", "sandbox")
    with caplog.at_level(logging.WARNING, logger="adflow"):
        for raw in ("0", "-4", "nope", "nan"):
            monkeypatch.setenv("ADFLOW_QPS", raw)
            appconfig._number_notes.clear()
            assert _qps_limit() == 1.0
        assert "nope" not in caplog.text
        assert "-4" not in caplog.text
        assert "nan" not in caplog.text
        monkeypatch.setenv("ADFLOW_QPS", "0.2")
        appconfig._number_notes.clear()
        assert _qps_limit() == 1.0
        monkeypatch.setenv("ADFLOW_QPS", "4")
        assert _qps_limit() == 4.0
    monkeypatch.setenv("ADFLOW_MODE", "mock")
    monkeypatch.setenv("ADFLOW_QPS", "0")
    assert _qps_limit("mock") == 0.0
    monkeypatch.delenv("ADFLOW_QPS", raising=False)
    assert _qps_limit("sandbox") == 1.0


def test_invalid_port_falls_back_to_8765(monkeypatch, tmp_path, caplog):
    _clear(monkeypatch)
    monkeypatch.setenv("ADFLOW_DATA", str(tmp_path))
    monkeypatch.setenv("ADFLOW_MODE", "mock")
    with caplog.at_level(logging.WARNING, logger="adflow"):
        monkeypatch.setenv("ADFLOW_PORT", "abc")
        assert load_config().port == 8765
        monkeypatch.setenv("ADFLOW_PORT", "0")
        appconfig._number_notes.clear()
        assert load_config().port == 8765
        monkeypatch.setenv("ADFLOW_PORT", "70000")
        appconfig._number_notes.clear()
        assert load_config().port == 8765
        monkeypatch.setenv("ADFLOW_MOCK_PORT", "nope")
        appconfig._number_notes.clear()
        assert load_config().mock_port == 8091
    assert "8765" in caplog.text
    assert "abc" not in caplog.text
    monkeypatch.setenv("ADFLOW_PORT", "18765")
    assert load_config().port == 18765


def test_other_numeric_knobs_reject_garbage(monkeypatch, caplog):
    _clear(monkeypatch)
    monkeypatch.setenv("ADFLOW_REQUEST_TIMEOUT", "abc")
    monkeypatch.setenv("ADFLOW_LATE_MARGIN", "-9")
    monkeypatch.setenv("ADFLOW_STATUS_LAG", "nope")
    with caplog.at_level(logging.WARNING, logger="adflow"):
        assert request_timeout() == 30.0
        assert late_margin() == 5.0
        from tiktok_api import _status_lag

        assert _status_lag() == 60.0
    assert "abc" not in caplog.text
    monkeypatch.setenv("ADFLOW_REQUEST_TIMEOUT", "12")
    assert request_timeout() == 12.0
    monkeypatch.setenv("ADFLOW_REQUEST_TIMEOUT", "0.2")
    assert request_timeout() == 1.0
