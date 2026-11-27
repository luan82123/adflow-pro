"""M1: change_log và write_plans. Không lưu token."""

import sqlite3
import threading
from pathlib import Path

from writeplan import execute, prepare


def test_consume_plan_rejects_reuse_expiry_actor_and_digest(app):
    store = app.extensions["adflow"]["store"]
    plan = prepare(
        store,
        "monitor",
        [{"advertiser_id": "1", "level": "adgroup", "object_id": "g", "field": "budget", "old": 1000000, "new": 1100000, "currency": "VND"}],
        "admin@adflow.local",
    )
    assert plan["blocked_count"] == 0
    first = store.consume_plan(plan["plan_id"], "admin@adflow.local", plan["digest"])
    assert first
    assert store.consume_plan(plan["plan_id"], "admin@adflow.local", plan["digest"]) is None
    expired = prepare(
        store,
        "monitor",
        [{"advertiser_id": "1", "level": "adgroup", "object_id": "g", "field": "status", "old": "ENABLE", "new": "DISABLE", "currency": "VND"}],
        "admin@adflow.local",
    )
    store._write("UPDATE write_plans SET expires_at = ? WHERE plan_id = ?", ("2000-01-01 00:00:00", expired["plan_id"]))
    assert store.consume_plan(expired["plan_id"], "admin@adflow.local", expired["digest"]) is None
    other = prepare(
        store,
        "monitor",
        [{"advertiser_id": "1", "level": "adgroup", "object_id": "g2", "field": "status", "old": "ENABLE", "new": "DISABLE", "currency": "VND"}],
        "admin@adflow.local",
    )
    assert store.consume_plan(other["plan_id"], "someone-else", other["digest"]) is None
    assert store.consume_plan(other["plan_id"], "admin@adflow.local", "not-the-digest") is None


def test_two_threads_consume_one_plan(app):
    store = app.extensions["adflow"]["store"]
    plan = prepare(
        store,
        "monitor",
        [{"advertiser_id": "1", "level": "adgroup", "object_id": "race", "field": "status", "old": "ENABLE", "new": "DISABLE", "currency": "VND"}],
        "admin@adflow.local",
    )
    results = []

    def take():
        results.append(store.consume_plan(plan["plan_id"], "admin@adflow.local", plan["digest"]))

    threads = [threading.Thread(target=take) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(item is not None for item in results) == 1


def test_second_confirm_is_required_before_the_plan_is_used(app):
    store = app.extensions["adflow"]["store"]
    plan = prepare(
        store,
        "monitor",
        [{"advertiser_id": "1", "level": "adgroup", "object_id": "w", "field": "budget", "old": 1_000_000, "new": 6_000_000, "currency": "VND"}],
        "admin@adflow.local",
    )
    assert plan["needs_second_confirm"] is True
    refused = execute(store, plan["plan_id"], "admin@adflow.local", plan["digest"], False, lambda item: {"request_id": "x"})
    assert refused["ok"] is False
    allowed = execute(store, plan["plan_id"], "admin@adflow.local", plan["digest"], True, lambda item: {"request_id": "rid-plan"})
    assert allowed["ok"] is True
    row = store.list_changes({"advertiser_id": "1"})[0]
    assert row["request_id"] == "rid-plan"
    assert row["outcome"] == "success"


def test_live_mode_does_not_consume_a_new_write_plan(app, monkeypatch):
    from appconfig import bind_runtime_config

    store = app.extensions["adflow"]["store"]
    plan = prepare(
        store,
        "web",
        [{"advertiser_id": "1", "level": "adgroup", "object_id": "live", "field": "budget", "old": 1_000_000, "new": 1_100_000, "currency": "VND"}],
        "admin@adflow.local",
    )
    config = app.extensions["adflow"]["config"]
    bind_runtime_config(None)
    monkeypatch.setenv("ADFLOW_MODE", "live")
    store.set_setting("allow_live_bulk_writes", "0")
    try:
        refused = execute(store, plan["plan_id"], "admin@adflow.local", plan["digest"], True, lambda item: {"request_id": "nope"})
        assert refused["ok"] is False
        assert store.get_plan(plan["plan_id"])["used_at"] in (None, "")
        store.set_setting("allow_live_bulk_writes", "1")
        allowed = execute(store, plan["plan_id"], "admin@adflow.local", plan["digest"], True, lambda item: {"request_id": "live-ok"})
        assert allowed["ok"] is True
    finally:
        bind_runtime_config(config)


def test_opening_an_old_database_twice_keeps_existing_rows(tmp_path):
    path = Path(tmp_path) / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute("INSERT INTO settings (key, value) VALUES ('kept', 'yes')")
    conn.commit()
    conn.close()
    from storage import Storage

    first = Storage(path, b"0" * 32)
    assert first.get_setting("kept") == "yes"
    first.log_change(actor="scheduler", source="monitor", mode="mock", field="budget", outcome="blocked")
    first.close() if hasattr(first, "close") else None
    second = Storage(path, b"0" * 32)
    assert second.get_setting("kept") == "yes"
    assert second.list_changes({})
    third = Storage(path, b"0" * 32)
    assert third.get_setting("kept") == "yes"
    assert third.list_changes({})
