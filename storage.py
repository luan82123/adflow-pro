"""SQLite. access_token và app secret được mã hoá AES-256-GCM trước khi ghi."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from redact import redact
from security import decrypt, encrypt
from tiktok_api import late_margin, request_timeout

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL,
    totp_secret TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_email TEXT,
    action TEXT NOT NULL,
    detail TEXT,
    ip TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tiktok_token (
    id INTEGER PRIMARY KEY,
    access_token_enc TEXT NOT NULL,
    advertiser_ids TEXT,
    scope TEXT,
    obtained_at TEXT NOT NULL,
    token_mode TEXT NOT NULL DEFAULT 'live'
);
CREATE TABLE IF NOT EXISTS oauth_states (
    state TEXT PRIMARY KEY,
    created_at INTEGER NOT NULL,
    used INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS broker_sessions (
    nonce TEXT PRIMARY KEY,
    priv_enc TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    used INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS business_centers (
    bc_id TEXT PRIMARY KEY,
    name TEXT,
    raw_json TEXT,
    synced_at TEXT
);
CREATE TABLE IF NOT EXISTS ad_accounts (
    advertiser_id TEXT PRIMARY KEY,
    bc_id TEXT,
    name TEXT,
    status TEXT,
    currency TEXT,
    balance REAL,
    raw_json TEXT
);
CREATE TABLE IF NOT EXISTS bc_account_links (
    bc_id TEXT NOT NULL,
    advertiser_id TEXT NOT NULL,
    advertiser_role TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (bc_id, advertiser_id)
);
CREATE TABLE IF NOT EXISTS pixels (
    pixel_id TEXT PRIMARY KEY,
    bc_id TEXT,
    advertiser_id TEXT,
    name TEXT,
    pixel_code TEXT,
    raw_json TEXT
);
CREATE TABLE IF NOT EXISTS identities (
    identity_id TEXT NOT NULL,
    advertiser_id TEXT NOT NULL DEFAULT '',
    identity_type TEXT,
    display_name TEXT,
    raw_json TEXT,
    PRIMARY KEY (identity_id, advertiser_id)
);
CREATE TABLE IF NOT EXISTS bc_members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bc_id TEXT,
    email TEXT,
    user_role TEXT,
    user_id TEXT,
    raw_json TEXT
);
CREATE TABLE IF NOT EXISTS templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    spec_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT,
    template_id INTEGER,
    spec_json TEXT NOT NULL,
    dry_run INTEGER NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS job_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL,
    advertiser_id TEXT NOT NULL,
    overrides_json TEXT,
    status TEXT NOT NULL,
    error TEXT,
    result_json TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS monitor_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    metric TEXT NOT NULL,
    threshold REAL NOT NULL,
    action TEXT NOT NULL,
    action_percent REAL NOT NULL DEFAULT 10,
    mode TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    advertiser_id TEXT
);
CREATE TABLE IF NOT EXISTS monitor_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_id INTEGER,
    advertiser_id TEXT,
    status TEXT NOT NULL,
    mode TEXT,
    summary TEXT,
    diagnosis TEXT,
    payload_json TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS launch_claims (
    version_id TEXT NOT NULL,
    advertiser_id TEXT NOT NULL,
    status TEXT NOT NULL,
    job_id INTEGER,
    campaign_id TEXT,
    adgroup_id TEXT,
    ad_id TEXT,
    updated_at TEXT NOT NULL,
    inflight_job INTEGER NOT NULL DEFAULT 0,
    heartbeat_at TEXT NOT NULL DEFAULT '',
    late_until TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (version_id, advertiser_id)
);
CREATE TABLE IF NOT EXISTS media (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL,
    size INTEGER NOT NULL DEFAULT 0,
    path TEXT NOT NULL,
    video_id TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'video',
    created_at TEXT NOT NULL,
    owner_email TEXT NOT NULL DEFAULT '',
    content_hash TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS media_videos (
    media_id INTEGER NOT NULL,
    advertiser_id TEXT NOT NULL,
    video_id TEXT NOT NULL,
    PRIMARY KEY (media_id, advertiser_id)
);
CREATE TABLE IF NOT EXISTS video_bindings (
    source_video_id TEXT NOT NULL,
    advertiser_id TEXT NOT NULL,
    video_id TEXT NOT NULL,
    PRIMARY KEY (source_video_id, advertiser_id)
);
CREATE TABLE IF NOT EXISTS media_covers (
    cache_key TEXT NOT NULL,
    advertiser_id TEXT NOT NULL,
    image_id TEXT NOT NULL,
    PRIMARY KEY (cache_key, advertiser_id)
);
CREATE TABLE IF NOT EXISTS wizard_drafts (
    id TEXT PRIMARY KEY,
    user_email TEXT,
    name TEXT,
    spec_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    consumed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS late_reconcile (
    id INTEGER PRIMARY KEY,
    version_id TEXT NOT NULL,
    advertiser_id TEXT NOT NULL,
    job_id INTEGER NOT NULL,
    item_index INTEGER NOT NULL DEFAULT 0,
    mode TEXT NOT NULL DEFAULT '',
    bodies_json TEXT NOT NULL,
    created_json TEXT NOT NULL,
    arm_enable INTEGER NOT NULL DEFAULT 0,
    until_at TEXT NOT NULL,
    protect_claim INTEGER NOT NULL DEFAULT 0,
    next_at TEXT NOT NULL DEFAULT '',
    phase TEXT NOT NULL DEFAULT 'dense',
    ticks INTEGER NOT NULL DEFAULT 0,
    last_fault TEXT NOT NULL DEFAULT '',
    opened_at TEXT NOT NULL DEFAULT '',
    scan_fails INTEGER NOT NULL DEFAULT 0,
    UNIQUE(version_id, advertiser_id)
);
CREATE TABLE IF NOT EXISTS license_store (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    token TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS change_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    actor TEXT NOT NULL,
    source TEXT NOT NULL,
    mode TEXT NOT NULL,
    advertiser_id TEXT,
    level TEXT,
    object_id TEXT,
    field TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT,
    outcome TEXT NOT NULL,
    guard_status TEXT,
    guard_reasons TEXT,
    tiktok_code TEXT,
    tiktok_message TEXT,
    request_id TEXT,
    plan_id TEXT,
    currency TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_change_log_time ON change_log(created_at);
CREATE TABLE IF NOT EXISTS write_plans (
    plan_id TEXT PRIMARY KEY,
    actor TEXT NOT NULL,
    kind TEXT NOT NULL,
    items_json TEXT NOT NULL,
    digest TEXT NOT NULL,
    needs_second_confirm INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT
);
CREATE TABLE IF NOT EXISTS campaign_cache (
    advertiser_id TEXT NOT NULL,
    level TEXT NOT NULL,
    object_id TEXT NOT NULL,
    name TEXT,
    status TEXT,
    budget TEXT,
    budget_mode TEXT,
    raw_json TEXT,
    synced_at TEXT,
    PRIMARY KEY (advertiser_id, level, object_id)
);
CREATE INDEX IF NOT EXISTS idx_campaign_cache_level_adv ON campaign_cache(level, advertiser_id);
CREATE TABLE IF NOT EXISTS read_jobs (
    job_id TEXT PRIMARY KEY,
    actor TEXT NOT NULL DEFAULT '',
    level TEXT NOT NULL DEFAULT '',
    advertiser_ids TEXT NOT NULL DEFAULT '[]',
    state TEXT NOT NULL DEFAULT 'running',
    per_account TEXT NOT NULL DEFAULT '{}',
    started_at TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS account_status_meta (
    advertiser_id TEXT PRIMARY KEY,
    checked_at TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    error_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS report_cache (
    cache_key TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS user_prefs (
    email TEXT NOT NULL,
    pref_key TEXT NOT NULL,
    value TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (email, pref_key)
);
CREATE TABLE IF NOT EXISTS pixel_event_cache (
    advertiser_id TEXT NOT NULL,
    pixel_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (advertiser_id, pixel_id)
);
CREATE TABLE IF NOT EXISTS fx_rates (
    version INTEGER PRIMARY KEY AUTOINCREMENT,
    rates_json TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS account_sync_meta (
    advertiser_id TEXT NOT NULL,
    level TEXT NOT NULL,
    synced_at TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    error_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (advertiser_id, level)
);
"""


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _utc_now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())


def _seconds_until_storage(stamp: str) -> float | None:
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            moment = datetime.strptime(stamp, fmt)
        except ValueError:
            continue
        return (moment - datetime.now()).total_seconds()
    return None


def _now_precise() -> str:
    """Mốc chờ request đang bay. Độ phân giải giây làm grace ngắn bị bỏ qua."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")


def _claim_ids(created: dict | None) -> tuple[str, str, str]:
    created = created or {}
    ads = created.get("ad_ids") or []
    return (
        str(created.get("campaign_id") or ""),
        str(created.get("adgroup_id") or ""),
        str(ads[0] if ads else ""),
    )


class Storage:
    def __init__(self, db_path: Path, token_key: bytes):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.token_key = token_key
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=15)
        self._conn.row_factory = sqlite3.Row
        # Hiệu năng: chế độ WAL + synchronous=NORMAL. Mặc định (journal xoá + FULL) mỗi lần commit
        # phải fsync ổ đĩa nhiều lần; job tạo QC / đọc lại ghi liên tục nên trang bị chờ khoá.
        # WAL vẫn an toàn khi tắt app đột ngột (chỉ có thể mất giao dịch cuối, không hỏng file).
        # Ổ mạng không hỗ trợ WAL thì SQLite giữ chế độ cũ, app vẫn chạy.
        try:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.DatabaseError:
            pass
        self._conn.executescript(SCHEMA)
        self._migrate_tokens()
        self._migrate_identities()
        self._migrate_bc_links()
        columns = {row[1] for row in self._conn.execute("PRAGMA table_info(users)")}
        if "session_epoch" not in columns:
            self._conn.execute("ALTER TABLE users ADD COLUMN session_epoch INTEGER NOT NULL DEFAULT 0")
        change_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(change_log)")}
        if change_columns and "currency" not in change_columns:
            self._conn.execute("ALTER TABLE change_log ADD COLUMN currency TEXT NOT NULL DEFAULT ''")
        draft_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(wizard_drafts)")}
        if "consumed" not in draft_columns:
            self._conn.execute("ALTER TABLE wizard_drafts ADD COLUMN consumed INTEGER NOT NULL DEFAULT 0")
        claim_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(launch_claims)")}
        if "adgroup_id" not in claim_columns:
            self._conn.execute("ALTER TABLE launch_claims ADD COLUMN adgroup_id TEXT")
        if "ad_id" not in claim_columns:
            self._conn.execute("ALTER TABLE launch_claims ADD COLUMN ad_id TEXT")
        if "inflight_job" not in claim_columns:
            self._conn.execute("ALTER TABLE launch_claims ADD COLUMN inflight_job INTEGER NOT NULL DEFAULT 0")
        if "heartbeat_at" not in claim_columns:
            self._conn.execute("ALTER TABLE launch_claims ADD COLUMN heartbeat_at TEXT NOT NULL DEFAULT ''")
        if "late_until" not in claim_columns:
            self._conn.execute("ALTER TABLE launch_claims ADD COLUMN late_until TEXT NOT NULL DEFAULT ''")
        late_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(late_reconcile)")}
        for name, ddl in (
            ("protect_claim", "INTEGER NOT NULL DEFAULT 0"),
            ("next_at", "TEXT NOT NULL DEFAULT ''"),
            ("phase", "TEXT NOT NULL DEFAULT 'dense'"),
            ("ticks", "INTEGER NOT NULL DEFAULT 0"),
            ("last_fault", "TEXT NOT NULL DEFAULT ''"),
            ("opened_at", "TEXT NOT NULL DEFAULT ''"),
            ("scan_fails", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if late_columns and name not in late_columns:
                self._conn.execute(f"ALTER TABLE late_reconcile ADD COLUMN {name} {ddl}")
        media_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(media)")}
        if media_columns and "owner_email" not in media_columns:
            self._conn.execute("ALTER TABLE media ADD COLUMN owner_email TEXT NOT NULL DEFAULT ''")
        if media_columns and "content_hash" not in media_columns:
            self._conn.execute("ALTER TABLE media ADD COLUMN content_hash TEXT NOT NULL DEFAULT ''")
        template_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(templates)")}
        if template_columns and "updated_at" not in template_columns:
            self._conn.execute("ALTER TABLE templates ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''")
        self._conn.commit()
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass

    def close(self) -> None:
        self._conn.close()

    def _write(self, sql: str, params: tuple = ()) -> int:
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return int(cur.lastrowid or 0)

    def _exec(self, sql: str, params: tuple = ()) -> int:
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return int(cur.rowcount or 0)

    def _all(self, sql: str, params: tuple = ()) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def _one(self, sql: str, params: tuple = ()) -> dict | None:
        rows = self._all(sql, params)
        return rows[0] if rows else None

    def audit(self, action: str, detail: str = "", user_email: str = "", ip: str = "") -> None:
        safe = redact(detail or "", *self._audit_secrets())
        self._write(
            "INSERT INTO audit_log (user_email, action, detail, ip, created_at) VALUES (?,?,?,?,?)",
            (user_email, action, safe[:2000], ip, _now()),
        )

    def _peek_token(self) -> str:
        """Token hiện tại, chỉ để xoá khỏi nhật ký. Không đưa ra giao diện."""
        return self.read_token() or self.read_token("sandbox") or ""

    def _audit_secrets(self) -> list[str]:
        found: list[str] = []
        for value in (self.read_token(), self.read_token("sandbox"), self.get_secret_setting("app_secret"), self._peek_token()):
            if value and len(value) >= 6 and value not in found:
                found.append(value)
        return found

    def recent_audit(self, limit: int = 50) -> list[dict]:
        return self._all("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,))

    def _clip(self, value: Any) -> str:
        text = "" if value is None else str(value)
        return redact(text, *self._audit_secrets())[:2000]

    def log_change(self, **fields) -> int:
        columns = (
            "actor", "source", "mode", "advertiser_id", "level", "object_id", "field",
            "old_value", "new_value", "outcome", "guard_status", "guard_reasons",
            "tiktok_code", "tiktok_message", "request_id", "plan_id", "currency",
        )
        values = [self._clip(fields.get(name, "")) for name in columns]
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO change_log (created_at, " + ", ".join(columns) + ") VALUES (?" + ", ?" * len(columns) + ")",
                [_now(), *values],
            )
            self._conn.commit()
            return int(cur.lastrowid or 0)

    def list_changes(self, filters: dict | None = None, limit: int = 50, offset: int = 0) -> list[dict]:
        filters = filters or {}
        clauses = []
        params: list[Any] = []
        if filters.get("advertiser_id"):
            clauses.append("advertiser_id = ?")
            params.append(str(filters["advertiser_id"]))
        if filters.get("outcome"):
            clauses.append("outcome = ?")
            params.append(str(filters["outcome"]))
        if filters.get("date_from"):
            clauses.append("created_at >= ?")
            params.append(str(filters["date_from"]))
        if filters.get("date_to"):
            clauses.append("created_at <= ?")
            params.append(str(filters["date_to"]) + " 23:59:59")
        if filters.get("plan_id"):
            clauses.append("plan_id = ?")
            params.append(str(filters["plan_id"]))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        params.extend([int(limit), int(offset)])
        return self._all(
            "SELECT * FROM change_log" + where + " ORDER BY id DESC LIMIT ? OFFSET ?",
            tuple(params),
        )

    def prune_changes(self, days: int = 180, max_rows: int = 20000) -> None:
        cutoff = (datetime.now() - timedelta(days=int(days))).strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            self._conn.execute("DELETE FROM change_log WHERE created_at < ?", (cutoff,))
            extra = self._conn.execute("SELECT COUNT(*) FROM change_log").fetchone()[0] - int(max_rows)
            if extra > 0:
                self._conn.execute(
                    "DELETE FROM change_log WHERE id IN (SELECT id FROM change_log ORDER BY id ASC LIMIT ?)",
                    (int(extra),),
                )
            self._conn.commit()

    def create_plan(self, plan_id: str, actor: str, kind: str, items_json: str, digest: str, needs_second_confirm: bool, expires_at: str) -> None:
        self._write(
            "INSERT INTO write_plans (plan_id, actor, kind, items_json, digest, needs_second_confirm, created_at, expires_at, used_at) VALUES (?,?,?,?,?,?,?,?,NULL)",
            (plan_id, actor, kind, items_json, digest, 1 if needs_second_confirm else 0, _now(), expires_at),
        )

    def get_plan(self, plan_id: str) -> dict | None:
        return self._one("SELECT * FROM write_plans WHERE plan_id = ?", (plan_id,))

    def replace_campaign_cache(self, advertiser_id: str, level: str, rows: list[dict], synced_at: str) -> None:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.execute(
                    "DELETE FROM campaign_cache WHERE advertiser_id = ? AND level = ?",
                    (str(advertiser_id), level),
                )
                for row in rows:
                    self._conn.execute(
                        "INSERT INTO campaign_cache (advertiser_id, level, object_id, name, status, budget, budget_mode, raw_json, synced_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?)",
                        (
                            str(advertiser_id),
                            level,
                            str(row.get("object_id") or ""),
                            str(row.get("name") or ""),
                            str(row.get("status") or ""),
                            "" if row.get("budget") is None else str(row.get("budget")),
                            str(row.get("budget_mode") or ""),
                            str(row.get("raw_json") or ""),
                            synced_at,
                        ),
                    )
                self._conn.commit()
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def list_campaign_cache(self, level: str | None = None, advertiser_id: str | None = None) -> list[dict]:
        clauses = []
        params: list[Any] = []
        if level:
            clauses.append("level = ?")
            params.append(level)
        if advertiser_id:
            clauses.append("advertiser_id = ?")
            params.append(str(advertiser_id))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        return self._all("SELECT * FROM campaign_cache" + where + " ORDER BY name, object_id", tuple(params))

    def campaign_cache_by_advertiser(self, level: str, advertiser_ids: list[str] | None = None) -> dict[str, list[dict]]:
        """Một truy vấn cho cả trang thay vì một truy vấn cho mỗi TKQC. Thứ tự trong từng TK như list_campaign_cache."""
        rows = self._all("SELECT * FROM campaign_cache WHERE level = ? ORDER BY name, object_id", (level,))
        wanted = {str(item) for item in advertiser_ids} if advertiser_ids is not None else None
        grouped: dict[str, list[dict]] = {}
        for row in rows:
            adv = str(row.get("advertiser_id") or "")
            if wanted is not None and adv not in wanted:
                continue
            grouped.setdefault(adv, []).append(row)
        return grouped

    def campaign_cache_last_synced(self, level: str) -> str:
        row = self._one("SELECT MAX(COALESCE(synced_at, '')) AS last FROM campaign_cache WHERE level = ?", (level,))
        return str((row or {}).get("last") or "")

    def campaign_cache_presence(self) -> set[tuple[str, str]]:
        """Các cặp (advertiser_id, level) đã có ít nhất một dòng cache."""
        rows = self._all("SELECT DISTINCT advertiser_id, level FROM campaign_cache")
        return {(str(row["advertiser_id"]), str(row["level"])) for row in rows}

    def count_campaign_cache(self) -> dict:
        rows = self._all("SELECT level, COUNT(*) AS n FROM campaign_cache GROUP BY level")
        found = {row["level"]: int(row["n"]) for row in rows}
        return {"campaign": found.get("campaign", 0), "adgroup": found.get("adgroup", 0)}

    # ---- QL-31: job đọc lại nền ----
    def create_read_job(self, job_id: str, actor: str, level: str, advertiser_ids: list[str], per_account: dict) -> None:
        self._exec(
            "INSERT INTO read_jobs (job_id, actor, level, advertiser_ids, state, per_account, started_at, finished_at) VALUES (?,?,?,?,?,?,?,?)",
            (job_id, actor, level, json.dumps(list(advertiser_ids)), "running", json.dumps(per_account, ensure_ascii=False), _utc_now(), ""),
        )

    def update_read_job(self, job_id: str, per_account: dict, state: str | None = None) -> None:
        if state and state != "running":
            self._exec(
                "UPDATE read_jobs SET per_account = ?, state = ?, finished_at = ? WHERE job_id = ?",
                (json.dumps(per_account, ensure_ascii=False), state, _utc_now(), job_id),
            )
        else:
            self._exec("UPDATE read_jobs SET per_account = ? WHERE job_id = ?", (json.dumps(per_account, ensure_ascii=False), job_id))

    def set_read_job_state(self, job_id: str, state: str) -> None:
        self._exec("UPDATE read_jobs SET state = ? WHERE job_id = ? AND state = 'running'", (state, job_id))

    def get_read_job(self, job_id: str) -> dict | None:
        row = self._one("SELECT * FROM read_jobs WHERE job_id = ?", (job_id,))
        if not row:
            return None
        for key, empty in (("advertiser_ids", []), ("per_account", {})):
            try:
                row[key] = json.loads(row.get(key) or "")
            except (TypeError, ValueError):
                row[key] = empty
        return row

    def running_read_job(self) -> dict | None:
        row = self._one("SELECT job_id FROM read_jobs WHERE state = 'running' ORDER BY started_at DESC LIMIT 1")
        return self.get_read_job(row["job_id"]) if row else None

    def fail_stale_read_jobs(self) -> None:
        """Job đọc chạy trong luồng của process. Mở app lại thì job cũ không còn chạy."""
        self._exec("UPDATE read_jobs SET state = 'interrupted', finished_at = ? WHERE state = 'running'", (_utc_now(),))

    def mark_account_sync(self, advertiser_id: str, level: str, synced_at: str = "", error: str = "") -> None:
        with self._lock:
            if error:
                self._conn.execute(
                    "INSERT INTO account_sync_meta (advertiser_id, level, synced_at, error, error_at) VALUES (?,?,?,?,?) "
                    "ON CONFLICT(advertiser_id, level) DO UPDATE SET error = excluded.error, error_at = excluded.error_at",
                    (str(advertiser_id), level, "", error[:500], _utc_now()),
                )
            else:
                self._conn.execute(
                    "INSERT INTO account_sync_meta (advertiser_id, level, synced_at, error, error_at) VALUES (?,?,?,?,?) "
                    "ON CONFLICT(advertiser_id, level) DO UPDATE SET synced_at = excluded.synced_at, error = '', error_at = ''",
                    (str(advertiser_id), level, synced_at, "", ""),
                )
            self._conn.commit()

    def account_sync_meta(self, level: str) -> dict[str, dict]:
        rows = self._all("SELECT * FROM account_sync_meta WHERE level = ?", (level,))
        return {str(row["advertiser_id"]): row for row in rows}

    # ---- QL-29: cache báo cáo + cột người dùng chọn ----
    def get_report_cache(self, key: str) -> dict | None:
        row = self._one("SELECT * FROM report_cache WHERE cache_key = ?", (key,))
        if not row or str(row.get("expires_at") or "") <= _utc_now():
            return None
        try:
            row["payload"] = json.loads(row.get("payload") or "null")
        except (TypeError, ValueError):
            return None
        return row

    def put_report_cache(self, key: str, payload, ttl_seconds: int) -> str:
        fetched = _utc_now()
        expires = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() + max(1, int(ttl_seconds))))
        self._exec(
            "INSERT INTO report_cache (cache_key, payload, fetched_at, expires_at) VALUES (?,?,?,?) "
            "ON CONFLICT(cache_key) DO UPDATE SET payload = excluded.payload, fetched_at = excluded.fetched_at, expires_at = excluded.expires_at",
            (key, json.dumps(payload, ensure_ascii=False), fetched, expires),
        )
        self._exec("DELETE FROM report_cache WHERE expires_at <= ?", (_utc_now(),))
        return fetched

    def get_pref(self, email: str, key: str, default: str = "") -> str:
        row = self._one("SELECT value FROM user_prefs WHERE email = ? AND pref_key = ?", (email or "", key))
        return str(row["value"]) if row else default

    def set_pref(self, email: str, key: str, value: str) -> None:
        self._exec(
            "INSERT INTO user_prefs (email, pref_key, value) VALUES (?,?,?) ON CONFLICT(email, pref_key) DO UPDATE SET value = excluded.value",
            (email or "", key, value),
        )

    # ---- QL-28: sự kiện theo pixel ----
    def get_pixel_events(self, advertiser_id: str, pixel_id: str) -> dict | None:
        row = self._one("SELECT * FROM pixel_event_cache WHERE advertiser_id = ? AND pixel_id = ?", (str(advertiser_id), str(pixel_id)))
        if not row:
            return None
        try:
            row["payload"] = json.loads(row.get("payload") or "null")
        except (TypeError, ValueError):
            return None
        return row

    def put_pixel_events(self, advertiser_id: str, pixel_id: str, payload: dict) -> str:
        fetched = _utc_now()
        self._exec(
            "INSERT INTO pixel_event_cache (advertiser_id, pixel_id, payload, fetched_at) VALUES (?,?,?,?) "
            "ON CONFLICT(advertiser_id, pixel_id) DO UPDATE SET payload = excluded.payload, fetched_at = excluded.fetched_at",
            (str(advertiser_id), str(pixel_id), json.dumps(payload, ensure_ascii=False), fetched),
        )
        return fetched

    # ---- QL-30: tỷ giá quy đổi (bản ghi chỉ thêm, không sửa) ----
    def add_fx_rates(self, rates_json: str, actor: str) -> int:
        return self._write(
            "INSERT INTO fx_rates (rates_json, actor, created_at) VALUES (?,?,?)",
            (rates_json, actor or "", _utc_now()),
        )

    def latest_fx_rates(self) -> dict | None:
        return self._one("SELECT * FROM fx_rates ORDER BY version DESC LIMIT 1")

    def list_fx_rates(self, limit: int = 10) -> list[dict]:
        return self._all("SELECT * FROM fx_rates ORDER BY version DESC LIMIT ?", (int(limit),))

    # ---- QL-32: trạng thái tài khoản ----
    def update_account_status(self, statuses: dict[str, str], checked_at: str) -> int:
        """Ghi trạng thái mới cho tài khoản đã đọc được. Tài khoản không có trong dict giữ nguyên."""
        changed = 0
        with self._lock:
            for adv, status in statuses.items():
                cur = self._conn.execute("UPDATE ad_accounts SET status = ? WHERE advertiser_id = ?", (str(status or ""), str(adv)))
                changed += int(cur.rowcount or 0)
                self._conn.execute(
                    "INSERT INTO account_status_meta (advertiser_id, checked_at, error, error_at) VALUES (?,?,?,?) "
                    "ON CONFLICT(advertiser_id) DO UPDATE SET checked_at = excluded.checked_at, error = '', error_at = ''",
                    (str(adv), checked_at, "", ""),
                )
            self._conn.commit()
        return changed

    def mark_account_status_error(self, advertiser_ids: list[str], error: str) -> None:
        with self._lock:
            for adv in advertiser_ids:
                self._conn.execute(
                    "INSERT INTO account_status_meta (advertiser_id, checked_at, error, error_at) VALUES (?,?,?,?) "
                    "ON CONFLICT(advertiser_id) DO UPDATE SET error = excluded.error, error_at = excluded.error_at",
                    (str(adv), "", error[:500], _utc_now()),
                )
            self._conn.commit()

    def account_status_meta(self) -> dict[str, dict]:
        return {str(row["advertiser_id"]): row for row in self._all("SELECT * FROM account_status_meta")}

    def inflight_advertisers(self) -> set[str]:
        rows = self._all("SELECT advertiser_id FROM launch_claims WHERE COALESCE(inflight_job, 0) != 0")
        return {str(row["advertiser_id"]) for row in rows if row.get("advertiser_id")}

    def consume_plan(self, plan_id: str, actor: str, digest: str, before_commit=None) -> dict | None:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute("SELECT * FROM write_plans WHERE plan_id = ?", (plan_id,)).fetchone()
                if row is None:
                    self._conn.execute("ROLLBACK")
                    return None
                found = dict(row)
                actual = hashlib.sha256(str(found.get("items_json") or "").encode("utf-8")).hexdigest()
                if (
                    found.get("used_at")
                    or found.get("actor") != actor
                    or found.get("digest") != digest
                    or actual != digest
                    or actual != str(found.get("digest") or "")
                    or str(found.get("expires_at") or "") <= _now()
                ):
                    self._conn.execute("ROLLBACK")
                    return None
                cur = self._conn.execute(
                    "UPDATE write_plans SET used_at = ? WHERE plan_id = ? AND used_at IS NULL",
                    (_now(), plan_id),
                )
                if int(cur.rowcount or 0) != 1:
                    self._conn.execute("ROLLBACK")
                    return None
                if before_commit is not None:
                    refusal = before_commit()
                    if refusal:
                        self._conn.execute("ROLLBACK")
                        return {"_guard_refusal": refusal}
                self._conn.commit()
                return found
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def get_setting(self, key: str, default: str = "") -> str:
        row = self._one("SELECT value FROM settings WHERE key = ?", (key,))
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        self._write(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def set_secret_setting(self, key: str, plaintext: str) -> None:
        self.set_setting(key, "enc:" + encrypt(self.token_key, plaintext) if plaintext else "")

    def get_secret_setting(self, key: str) -> str:
        raw = self.get_setting(key, "")
        if not raw:
            return ""
        if raw.startswith("enc:"):
            return decrypt(self.token_key, raw[4:])
        return ""

    def save_wizard_draft(self, draft_id: str, spec: dict, name: str, email: str = "") -> None:
        self._write(
            "INSERT INTO wizard_drafts (id, user_email, name, spec_json, updated_at, consumed) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET user_email = excluded.user_email, name = excluded.name, "
            "spec_json = excluded.spec_json, updated_at = excluded.updated_at, consumed = 0",
            (draft_id, email, name, json.dumps(spec, ensure_ascii=False), _now(), 0),
        )

    def claim_launch(self, version_id: str) -> bool:
        """Một phiên bản mẫu chỉ được tạo thật một lần. rowcount == 1 là người thắng."""
        if not version_id:
            return False
        stamp = f"pending:{time.time()}"
        with self._lock:
            self._conn.commit()
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                cur = self._conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO NOTHING",
                    (f"launched:{version_id}", stamp),
                )
                won = cur.rowcount == 1
                if won:
                    self._conn.execute(
                        "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (f"launch_beat:{version_id}", str(time.time())),
                    )
                    self._conn.commit()
                else:
                    self._conn.rollback()
                return won
            except Exception:
                self._conn.rollback()
                raise

    def complete_launch(self, version_id: str, job_id: int) -> None:
        self.set_setting(f"launched:{version_id}", str(job_id))
        self.set_setting(f"job_version:{job_id}", version_id)
        self.set_setting(f"launch_beat:{version_id}", str(time.time()))

    def release_launch(self, version_id: str) -> None:
        self._write("DELETE FROM settings WHERE key = ? AND value LIKE 'pending%'", (f"launched:{version_id}",))

    def touch_launch(self, version_id: str) -> None:
        if version_id:
            self.set_setting(f"launch_beat:{version_id}", str(time.time()))

    def claim_accounts(self, version_id: str, advertiser_ids: list[str]) -> list[str]:
        """Giành từng tài khoản. Chỉ id có rowcount == 1 được tạo chiến dịch."""
        won: list[str] = []
        if not version_id:
            return won
        with self._lock:
            self._conn.commit()
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                for advertiser_id in advertiser_ids:
                    cur = self._conn.execute(
                        "INSERT INTO settings (key, value) VALUES (?, '1') ON CONFLICT(key) DO NOTHING",
                        (f"launched_account:{version_id}:{advertiser_id}",),
                    )
                    if cur.rowcount == 1:
                        won.append(str(advertiser_id))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return won

    def release_account(self, version_id: str, advertiser_id: str) -> None:
        """Bỏ khoá follow-up. Claim đã có object thì để partial để chạy tiếp level còn thiếu."""
        row = self.get_launch_claim(version_id, advertiser_id)
        if row and row.get("status") != "created":
            has_object = any(row.get(key) for key in ("campaign_id", "adgroup_id", "ad_id"))
            self._write(
                "UPDATE launch_claims SET status = ?, updated_at = ? WHERE version_id = ? AND advertiser_id = ? AND status != 'created'",
                ("partial" if has_object else "failed", _now(), version_id, str(advertiser_id)),
            )
        self._write("DELETE FROM settings WHERE key = ?", (f"launched_account:{version_id}:{advertiser_id}",))

    def force_launch_ids(self, version_id: str, advertiser_id: str, created: dict | None, owner_job_id: int | None = None) -> None:
        """Ghi đè ID. Dùng khi ID cũ không thuộc tài khoản này."""
        campaign_id, adgroup_id, ad_id = _claim_ids(created)
        extra, params = self._owner_clause(owner_job_id)
        self._exec(
            "UPDATE launch_claims SET campaign_id = ?, adgroup_id = ?, ad_id = ?, updated_at = ? "
            "WHERE version_id = ? AND advertiser_id = ? AND status != 'created'" + extra,
            (campaign_id, adgroup_id, ad_id, _now(), version_id, str(advertiser_id), *params),
        )

    def resolve_launch_claim(self, version_id: str, advertiser_id: str, campaign_id: str, adgroup_id: str = "", ad_id: str = "") -> bool:
        """Chỉ ghi ID khi claim đang trùng dấu. Trả về False nếu không có dòng nào đổi."""
        status = "created" if campaign_id and adgroup_id and ad_id else "partial"
        with self._lock:
            cur = self._conn.execute(
                "UPDATE launch_claims SET status = ?, campaign_id = ?, adgroup_id = ?, ad_id = ?, updated_at = ? "
                "WHERE version_id = ? AND advertiser_id = ? AND status = 'conflict'",
                (status, campaign_id, adgroup_id, ad_id, _now(), version_id, str(advertiser_id)),
            )
            self._conn.commit()
            changed = cur.rowcount == 1
        if changed and status != "created":
            self._write("DELETE FROM settings WHERE key = ?", (f"launched_account:{version_id}:{advertiser_id}",))
        return changed

    def _owner_clause(self, owner_job_id: int | None) -> tuple[str, tuple]:
        if owner_job_id is None:
            return "", ()
        return " AND job_id = ?", (int(owner_job_id),)

    def note_launch_ids(self, version_id: str, advertiser_id: str, created: dict | None, owner_job_id: int | None = None) -> int:
        campaign_id, adgroup_id, ad_id = _claim_ids(created)
        extra, params = self._owner_clause(owner_job_id)
        return self._exec(
            "UPDATE launch_claims SET "
            "campaign_id = CASE WHEN COALESCE(campaign_id, '') = '' THEN ? ELSE campaign_id END, "
            "adgroup_id = CASE WHEN COALESCE(adgroup_id, '') = '' THEN ? ELSE adgroup_id END, "
            "ad_id = CASE WHEN COALESCE(ad_id, '') = '' THEN ? ELSE ad_id END, "
            "updated_at = ? WHERE version_id = ? AND advertiser_id = ?" + extra,
            (campaign_id, adgroup_id, ad_id, _now(), version_id, str(advertiser_id), *params),
        )

    def record_launch_progress(self, version_id: str, advertiser_id: str, created: dict | None, outcome: str, owner_job_id: int | None = None) -> int:
        """created khi đủ 3 level. unknown khi chưa chắc. partial khi đã có object nhưng còn thiếu."""
        campaign_id, adgroup_id, ad_id = _claim_ids(created)
        complete = bool(campaign_id and adgroup_id and ad_id)
        if outcome == "conflict":
            status = "conflict"
        elif outcome == "ambiguous":
            status = "unknown"
        elif complete:
            status = "created"
        elif campaign_id or adgroup_id or ad_id:
            status = "partial"
        else:
            status = "failed"
        self.note_launch_ids(version_id, advertiser_id, created, owner_job_id)
        extra, params = self._owner_clause(owner_job_id)
        changed = self._exec(
            "UPDATE launch_claims SET status = CASE WHEN status = 'created' THEN 'created' ELSE ? END, updated_at = ? "
            "WHERE version_id = ? AND advertiser_id = ?" + extra,
            (status, _now(), version_id, str(advertiser_id), *params),
        )
        if changed and status != "created":
            self._write("DELETE FROM settings WHERE key = ?", (f"launched_account:{version_id}:{advertiser_id}",))
        return changed

    def mark_inflight(self, version_id: str, advertiser_id: str, job_id: int) -> bool:
        """Đánh dấu worker này đang giữ request. late_until là hạn request có thể tới TikTok sau timeout."""
        if not version_id or not job_id:
            return False
        window = request_timeout() + late_margin()
        late = (datetime.now() + timedelta(seconds=max(0.0, window))).strftime("%Y-%m-%d %H:%M:%S.%f")
        return self._exec(
            "UPDATE launch_claims SET inflight_job = ?, heartbeat_at = ?, late_until = ? "
            "WHERE version_id = ? AND advertiser_id = ? AND job_id = ?",
            (int(job_id), _now_precise(), late, version_id, str(advertiser_id), int(job_id)),
        ) == 1

    def touch_inflight(self, version_id: str, advertiser_id: str, job_id: int) -> None:
        self._exec(
            "UPDATE launch_claims SET heartbeat_at = ? WHERE version_id = ? AND advertiser_id = ? AND inflight_job = ? AND job_id = ?",
            (_now_precise(), version_id, str(advertiser_id), int(job_id), int(job_id)),
        )

    def clear_inflight(self, version_id: str, advertiser_id: str, job_id: int, release_late: bool = False) -> None:
        late_sql = ", late_until = ''" if release_late else ""
        self._exec(
            "UPDATE launch_claims SET inflight_job = 0, heartbeat_at = ''" + late_sql +
            " WHERE version_id = ? AND advertiser_id = ? AND inflight_job = ?",
            (version_id, str(advertiser_id), int(job_id)),
        )

    def schedule_late_reconcile(
        self,
        version_id: str,
        advertiser_id: str,
        job_id: int,
        item_index: int,
        mode: str,
        bodies: dict,
        created: dict,
        arm_enable: bool,
        seconds: float,
    ) -> None:
        """Nhớ marker của request mơ hồ để quét lại sau khi request có thể tới muộn."""
        if not version_id or not advertiser_id:
            return
        until = (datetime.now() + timedelta(seconds=max(1.0, float(seconds)))).strftime("%Y-%m-%d %H:%M:%S.%f")
        opened = _now_precise()
        self._write(
            "INSERT INTO late_reconcile (version_id, advertiser_id, job_id, item_index, mode, bodies_json, created_json, arm_enable, until_at, protect_claim, next_at, phase, ticks, last_fault, opened_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,0,'','dense',0,'',?) "
            "ON CONFLICT(version_id, advertiser_id) DO UPDATE SET "
            "job_id = excluded.job_id, item_index = excluded.item_index, mode = excluded.mode, "
            "bodies_json = excluded.bodies_json, created_json = excluded.created_json, "
            "arm_enable = MAX(late_reconcile.arm_enable, excluded.arm_enable), until_at = excluded.until_at, "
            "protect_claim = 0, next_at = '', phase = 'dense', ticks = 0, last_fault = '', opened_at = excluded.opened_at",
            (
                version_id,
                str(advertiser_id),
                int(job_id or 0),
                int(item_index or 0),
                mode or "",
                json.dumps(bodies or {}, ensure_ascii=False),
                json.dumps(created or {}, ensure_ascii=False),
                1 if arm_enable else 0,
                until,
                opened,
            ),
        )

    def _hydrate_late(self, row: dict) -> dict:
        row["bodies"] = json.loads(row.get("bodies_json") or "{}")
        row["created"] = json.loads(row.get("created_json") or "{}")
        left = _seconds_until_storage(str(row.get("until_at") or ""))
        row["expired"] = left is not None and left <= 0
        return row

    def due_late_reconcile(self) -> list[dict]:
        """Hàng đến hạn quét. Hết hạn không bị xoá ở đây — caller quyết định đuôi 24 giờ hoặc chốt."""
        due = []
        for row in self._all("SELECT * FROM late_reconcile"):
            nxt = _seconds_until_storage(str(row.get("next_at") or ""))
            if nxt is not None and nxt > 0:
                continue
            due.append(self._hydrate_late(row))
        return due

    def late_reconcile_active(self, version_id: str) -> bool:
        if not version_id:
            return False
        return self._one("SELECT id FROM late_reconcile WHERE version_id = ?", (version_id,)) is not None

    def set_late_reconcile_state(self, version_id: str, advertiser_id: str, created: dict, arm_enable: bool, last_fault: str = "") -> None:
        self._write(
            "UPDATE late_reconcile SET created_json = ?, arm_enable = ?, last_fault = ? WHERE version_id = ? AND advertiser_id = ?",
            (json.dumps(created or {}, ensure_ascii=False), 1 if arm_enable else 0, last_fault or "", version_id, str(advertiser_id)),
        )

    def get_late_reconcile(self, version_id: str, advertiser_id: str) -> dict | None:
        row = self._one(
            "SELECT * FROM late_reconcile WHERE version_id = ? AND advertiser_id = ?",
            (version_id, str(advertiser_id)),
        )
        return self._hydrate_late(row) if row else None

    def handover_late_reconcile(self, version_id: str, advertiser_id: str, job_id: int) -> None:
        """Chủ claim mới nhận hàng quét. Không được tắt object của claim nữa."""
        self._write(
            "UPDATE late_reconcile SET job_id = ?, protect_claim = 1, arm_enable = 1 WHERE version_id = ? AND advertiser_id = ? AND job_id != ?",
            (int(job_id), version_id, str(advertiser_id), int(job_id)),
        )

    def protect_late_reconcile(self, version_id: str, advertiser_id: str) -> None:
        """Bật lại thủ công: giữ claim, và vẫn thử bật cấp mẫu chọn ENABLE."""
        self._write(
            "UPDATE late_reconcile SET protect_claim = 1, arm_enable = 1 WHERE version_id = ? AND advertiser_id = ?",
            (version_id, str(advertiser_id)),
        )

    def transfer_claim_owner(self, version_id: str, advertiser_id: str, job_id: int) -> bool:
        """Lượt đã huỷ không còn là chủ claim."""
        return self._exec(
            "UPDATE launch_claims SET job_id = ?, updated_at = ? WHERE version_id = ? AND advertiser_id = ? AND job_id != ?",
            (int(job_id), _now_precise(), version_id, str(advertiser_id), int(job_id)),
        ) == 1

    def bump_scan_fails(self, version_id: str, advertiser_id: str) -> int:
        self._write(
            "UPDATE late_reconcile SET scan_fails = scan_fails + 1 WHERE version_id = ? AND advertiser_id = ?",
            (version_id, str(advertiser_id)),
        )
        row = self.get_late_reconcile(version_id, advertiser_id) or {}
        return int(row.get("scan_fails") or 1)

    def clear_scan_fails(self, version_id: str, advertiser_id: str) -> None:
        self._write(
            "UPDATE late_reconcile SET scan_fails = 0 WHERE version_id = ? AND advertiser_id = ?",
            (version_id, str(advertiser_id)),
        )

    def mark_late_due(self, version_id: str, advertiser_id: str) -> None:
        """Bật lại không chờ nhịp đuôi. Tick kế được nhận ngay."""
        self._write(
            "UPDATE late_reconcile SET next_at = '' WHERE version_id = ? AND advertiser_id = ?",
            (version_id, str(advertiser_id)),
        )

    def schedule_late_next(self, version_id: str, advertiser_id: str, delay: float, bump: bool = True) -> None:
        nxt = (datetime.now() + timedelta(seconds=max(0.0, float(delay)))).strftime("%Y-%m-%d %H:%M:%S.%f")
        ticks_sql = ", ticks = ticks + 1" if bump else ""
        self._write(
            "UPDATE late_reconcile SET next_at = ?" + ticks_sql + " WHERE version_id = ? AND advertiser_id = ?",
            (nxt, version_id, str(advertiser_id)),
        )

    def extend_late_tail(self, version_id: str, advertiser_id: str, seconds: float, delay: float) -> None:
        until = (datetime.now() + timedelta(seconds=max(1.0, float(seconds)))).strftime("%Y-%m-%d %H:%M:%S.%f")
        nxt = (datetime.now() + timedelta(seconds=max(1.0, float(delay)))).strftime("%Y-%m-%d %H:%M:%S.%f")
        self._write(
            "UPDATE late_reconcile SET phase = 'tail', until_at = ?, next_at = ?, ticks = 0 WHERE version_id = ? AND advertiser_id = ?",
            (until, nxt, version_id, str(advertiser_id)),
        )

    def delete_late_reconcile(self, version_id: str, advertiser_id: str) -> None:
        self._write("DELETE FROM late_reconcile WHERE version_id = ? AND advertiser_id = ?", (version_id, str(advertiser_id)))

    def release_cancelled_account_locks(self, version_id: str, advertiser_ids: list[str]) -> None:
        """Lượt đã huỷ không được giữ khoá, để Tạo thật sau đó nhận lại và bật object."""
        for advertiser_id in advertiser_ids:
            claim = self.get_launch_claim(version_id, advertiser_id) or {}
            owner = int(claim.get("job_id") or 0)
            if not owner or self.get_setting(f"job_cancel:{owner}") != "1":
                continue
            job = self.get_job(owner) or {}
            if job.get("status") in ("queued", "running"):
                continue
            self._write("DELETE FROM settings WHERE key = ?", (f"launched_account:{version_id}:{advertiser_id}",))

    def finalize_succeeded_claims(self) -> int:
        """Item đã success mà claim còn pending: chốt created. Race kill -9 sau khi ghi item."""
        fixed = 0
        for row in self._all("SELECT * FROM launch_claims WHERE status = 'pending'"):
            job = self.get_job(int(row["job_id"] or 0))
            if not job:
                continue
            for item in job["items"]:
                if str(item["advertiser_id"]) != str(row["advertiser_id"]) or item["status"] != "success":
                    continue
                created = ((item.get("result") or {}).get("created")) or {}
                campaign = str(created.get("campaign_id") or row.get("campaign_id") or "")
                adgroup = str(created.get("adgroup_id") or row.get("adgroup_id") or "")
                ads = list(created.get("ad_ids") or [])
                if not ads and row.get("ad_id"):
                    ads = [row["ad_id"]]
                if not (campaign and adgroup and ads):
                    continue
                self.record_launch_progress(
                    row["version_id"],
                    str(row["advertiser_id"]),
                    {"campaign_id": campaign, "adgroup_id": adgroup, "ad_ids": ads},
                    "ok",
                    int(row["job_id"] or 0),
                )
                fixed += 1
        return fixed

    def get_launch_claim(self, version_id: str, advertiser_id: str) -> dict | None:
        return self._one(
            "SELECT * FROM launch_claims WHERE version_id = ? AND advertiser_id = ?",
            (version_id, str(advertiser_id)),
        )

    def acquire_launch_claim(self, version_id: str, advertiser_id: str, job_id: int) -> str:
        """Trả về owned, resume, created hoặc busy. Gọi trước API tạo thật."""
        advertiser_id = str(advertiser_id)
        now = _now()
        with self._lock:
            self._conn.commit()
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                cur = self._conn.execute(
                    "INSERT INTO launch_claims (version_id, advertiser_id, status, job_id, campaign_id, updated_at) VALUES (?,?, 'pending', ?, '', ?) "
                    "ON CONFLICT(version_id, advertiser_id) DO NOTHING",
                    (version_id, advertiser_id, job_id, now),
                )
                if cur.rowcount == 1:
                    self._conn.commit()
                    return "owned"
                row = self._conn.execute(
                    "SELECT status, job_id, campaign_id FROM launch_claims WHERE version_id = ? AND advertiser_id = ?",
                    (version_id, advertiser_id),
                ).fetchone()
                status = row["status"] if row else ""
                owner = int(row["job_id"] or 0) if row else 0
                if status == "created":
                    self._conn.rollback()
                    return "created"
                if status == "pending" and owner == int(job_id):
                    self._conn.commit()
                    return "resume"
                if status == "pending" and owner != int(job_id):
                    flag = self._conn.execute(
                        "SELECT value FROM settings WHERE key = ?",
                        (f"job_cancel:{owner}",),
                    ).fetchone()
                    if flag and flag["value"] == "1":
                        self._conn.execute(
                            "UPDATE launch_claims SET status = 'pending', job_id = ?, updated_at = ? WHERE version_id = ? AND advertiser_id = ?",
                            (job_id, now, version_id, advertiser_id),
                        )
                        self._conn.commit()
                        return "owned"
                if status in ("failed", "unknown", "partial", "conflict"):
                    cur = self._conn.execute(
                        "UPDATE launch_claims SET status = 'pending', job_id = ?, updated_at = ? "
                        "WHERE version_id = ? AND advertiser_id = ? AND status = ?",
                        (job_id, now, version_id, advertiser_id, status),
                    )
                    if cur.rowcount == 1:
                        self._conn.commit()
                        return "owned"
                self._conn.rollback()
                return "busy"
            except Exception:
                self._conn.rollback()
                raise

    def real_job_ids(self, version_id: str) -> list[int]:
        ids: list[int] = []
        primary = self.get_setting(f"launched:{version_id}")
        if primary.isdigit():
            ids.append(int(primary))
        for row in self._all("SELECT key FROM settings WHERE key LIKE 'job_version:%' AND value = ?", (version_id,)):
            raw = row["key"].split(":", 1)[-1]
            if raw.isdigit() and int(raw) not in ids:
                ids.append(int(raw))
        return ids

    def covered_advertisers(self, version_id: str) -> set[str]:
        """Tài khoản đã đủ 3 level, hoặc đang nằm trong lượt tạo thật chưa xong."""
        covered: set[str] = set()
        for row in self._all("SELECT advertiser_id, status, job_id FROM launch_claims WHERE version_id = ?", (version_id,)):
            if row["status"] == "created":
                owner = int(row["job_id"] or 0)
                if owner and self.get_setting(f"job_cancel:{owner}") == "1":
                    continue
                covered.add(str(row["advertiser_id"]))
            elif row["status"] == "conflict":
                covered.add(str(row["advertiser_id"]))
        for job_id in self.real_job_ids(version_id):
            job = self.get_job(job_id)
            if not job or job.get("dry_run"):
                continue
            for item in job["items"]:
                active = job["status"] in ("queued", "running") and item["status"] in ("pending", "running", "queued")
                confirmed = item["status"] == "success" and not (item.get("result") or {}).get("unconfirmed")
                if confirmed or active:
                    covered.add(str(item["advertiser_id"]))
        return covered

    def stuck_pending_jobs(self, version_id: str) -> list[int]:
        """Job đã kết thúc nhưng còn item pending: khe crash giữa hai lần ghi khi Chạy lại."""
        stuck: list[int] = []
        for job_id in self.real_job_ids(version_id):
            job = self.get_job(job_id)
            if not job or job.get("dry_run") or job["status"] in ("queued", "running"):
                continue
            if any(item["status"] == "pending" for item in job["items"]):
                stuck.append(int(job_id))
        return stuck

    def requeue_for_retry(self, job_id: int, item_ids: list[int]) -> bool:
        """Đưa item về pending và job về queued trong cùng một transaction."""
        if not item_ids:
            return False
        now = _now()
        with self._lock:
            self._conn.commit()
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                changed = False
                for item_id in item_ids:
                    cur = self._conn.execute(
                        "UPDATE job_items SET status = 'pending', error = NULL, updated_at = ? "
                        "WHERE id = ? AND job_id = ? AND status IN ('failed', 'pending', 'success')",
                        (now, item_id, job_id),
                    )
                    if cur.rowcount:
                        changed = True
                if not changed:
                    self._conn.rollback()
                    return False
                self._conn.execute("UPDATE jobs SET status = 'queued', updated_at = ? WHERE id = ?", (now, job_id))
                self._conn.commit()
                return True
            except Exception:
                self._conn.rollback()
                raise

    def recover_stuck_launches(self, timeout_seconds: int = 60, only_version: str = "") -> list[str]:
        """Pending quá hạn: gắn vào job đã tạo, hoặc gỡ để chạy lại. Không tạo job mới."""
        now = time.time()
        changed: list[str] = []
        rows = self._all("SELECT key, value FROM settings WHERE key LIKE 'launched:%'")
        for row in rows:
            version = row["key"][len("launched:") :]
            if only_version and version != only_version:
                continue
            value = row["value"] or ""
            if value.isdigit() or not value.startswith("pending"):
                continue
            started = 0.0
            if ":" in value:
                try:
                    started = float(value.split(":", 1)[1])
                except ValueError:
                    started = 0.0
            beat_raw = self.get_setting(f"launch_beat:{version}")
            try:
                beat = float(beat_raw) if beat_raw else started
            except ValueError:
                beat = started
            if timeout_seconds and now - max(started, beat) < timeout_seconds:
                continue
            linked = self.real_job_ids(version)
            if linked:
                self.set_setting(row["key"], str(linked[-1]))
                changed.append(f"link:{version}:{linked[-1]}")
            else:
                self._write("DELETE FROM settings WHERE key = ? AND value LIKE 'pending%'", (row["key"],))
                changed.append(f"clear:{version}")
        return changed

    def delete_wizard_draft(self, draft_id: str) -> None:
        if draft_id:
            self._write("DELETE FROM wizard_drafts WHERE id = ?", (draft_id,))

    def purge_wizard_drafts(self, max_age_hours: int = 24) -> int:
        cutoff = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - max_age_hours * 3600))
        with self._lock:
            cur = self._conn.execute("DELETE FROM wizard_drafts WHERE updated_at < ?", (cutoff,))
            self._conn.commit()
            return int(cur.rowcount or 0)

    def get_wizard_draft(self, draft_id: str) -> dict | None:
        row = self._one("SELECT * FROM wizard_drafts WHERE id = ?", (draft_id,))
        if not row:
            return None
        row["spec"] = json.loads(row["spec_json"] or "{}")
        return row

    def installation_id(self) -> str:
        current = self.get_setting("installation_id")
        if current:
            return current
        value = uuid.uuid4().hex
        self.set_setting("installation_id", value)
        return value

    def save_license(self, token: str) -> None:
        self._write(
            "INSERT INTO license_store (id, token, updated_at) VALUES (1, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET token = excluded.token, updated_at = excluded.updated_at",
            (token.strip(), _now()),
        )

    def read_license_token(self) -> str:
        row = self._one("SELECT token FROM license_store WHERE id = 1")
        return row["token"] if row else ""

    def upsert_user(self, email: str, password_hash: str, role: str) -> None:
        existing = self._one("SELECT id FROM users WHERE email = ?", (email,))
        if existing:
            self._write(
                "UPDATE users SET password_hash = ?, role = ? WHERE email = ?",
                (password_hash, role, email),
            )
        else:
            self._write(
                "INSERT INTO users (email, password_hash, role, totp_secret, created_at) VALUES (?,?,?,?,?)",
                (email, password_hash, role, None, _now()),
            )

    def _open_user(self, row: dict | None) -> dict | None:
        if not row:
            return None
        secret = row.get("totp_secret") or ""
        if secret.startswith("enc:"):
            row["totp_secret"] = decrypt(self.token_key, secret[4:])
        return row

    def get_user(self, email: str) -> dict | None:
        return self._open_user(self._one("SELECT * FROM users WHERE email = ?", (email,)))

    def get_user_by_id(self, user_id: int) -> dict | None:
        return self._open_user(self._one("SELECT * FROM users WHERE id = ?", (user_id,)))

    def list_users(self) -> list[dict]:
        return self._all("SELECT id, email, role, created_at, CASE WHEN totp_secret IS NULL OR totp_secret = '' THEN 0 ELSE 1 END AS totp_on FROM users ORDER BY id")

    def bump_session_epoch(self, email: str) -> int:
        self._write("UPDATE users SET session_epoch = COALESCE(session_epoch, 0) + 1 WHERE email = ?", (email,))
        row = self._one("SELECT session_epoch FROM users WHERE email = ?", (email,))
        return int(row["session_epoch"] if row else 0)

    def set_totp(self, email: str, secret: str | None) -> None:
        stored = encrypt(self.token_key, secret) if secret else None
        if stored:
            stored = "enc:" + stored
        self._write("UPDATE users SET totp_secret = ? WHERE email = ?", (stored, email))

    def user_count(self) -> int:
        row = self._one("SELECT COUNT(*) AS n FROM users")
        return int(row["n"] if row else 0)

    def _migrate_identities(self) -> None:
        """PK cũ chỉ là identity_id. Giữ một dòng cho mỗi tài khoản. Cả bước nằm trong một giao dịch."""
        info = list(self._conn.execute("PRAGMA table_info(identities)"))
        pk = [row[1] for row in info if row[5]]
        if pk == ["identity_id", "advertiser_id"]:
            return
        with self._lock:
            if self._conn.in_transaction:
                self._conn.rollback()
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                self._conn.execute("DROP TABLE IF EXISTS identities_v2")
                self._conn.execute(
                    "CREATE TABLE identities_v2 ("
                    "identity_id TEXT NOT NULL, advertiser_id TEXT NOT NULL DEFAULT '', "
                    "identity_type TEXT, display_name TEXT, raw_json TEXT, "
                    "PRIMARY KEY (identity_id, advertiser_id))"
                )
                self._conn.execute(
                    "INSERT OR IGNORE INTO identities_v2 (identity_id, advertiser_id, identity_type, display_name, raw_json) "
                    "SELECT identity_id, COALESCE(advertiser_id, ''), identity_type, display_name, raw_json FROM identities"
                )
                self._conn.execute("DROP TABLE identities")
                self._conn.execute("ALTER TABLE identities_v2 RENAME TO identities")
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def _migrate_bc_links(self) -> None:
        """Bảng nối BC–tài khoản. Seed từ bc_id cũ, chạy lại không nhân bản."""
        with self._lock:
            if self._conn.in_transaction:
                self._conn.rollback()
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                self._conn.execute(
                    "CREATE TABLE IF NOT EXISTS bc_account_links ("
                    "bc_id TEXT NOT NULL, advertiser_id TEXT NOT NULL, "
                    "advertiser_role TEXT NOT NULL DEFAULT '', "
                    "PRIMARY KEY (bc_id, advertiser_id))"
                )
                self._conn.execute(
                    "INSERT OR IGNORE INTO bc_account_links (bc_id, advertiser_id, advertiser_role) "
                    "SELECT bc_id, advertiser_id, '' FROM ad_accounts "
                    "WHERE bc_id IS NOT NULL AND TRIM(bc_id) != ''"
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def _migrate_tokens(self) -> None:
        ddl = self._conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'tiktok_token'").fetchone()
        ddl_sql = str(ddl[0] if ddl else "")
        if "id = 1" in ddl_sql:
            self._conn.execute("ALTER TABLE tiktok_token RENAME TO tiktok_token_legacy")
            self._conn.execute(
                "CREATE TABLE tiktok_token ("
                "id INTEGER PRIMARY KEY, access_token_enc TEXT NOT NULL, advertiser_ids TEXT, "
                "scope TEXT, obtained_at TEXT NOT NULL, token_mode TEXT NOT NULL DEFAULT 'live')"
            )
            for row in self._conn.execute("SELECT * FROM tiktok_token_legacy"):
                mode = "live"
                try:
                    parsed = json.loads(row["scope"]) if row["scope"] else None
                except json.JSONDecodeError:
                    parsed = row["scope"]
                if parsed == "sandbox":
                    mode = "sandbox"
                self._conn.execute(
                    "INSERT INTO tiktok_token (access_token_enc, advertiser_ids, scope, obtained_at, token_mode) VALUES (?,?,?,?,?)",
                    (row["access_token_enc"], row["advertiser_ids"], row["scope"], row["obtained_at"], mode),
                )
            self._conn.execute("DROP TABLE tiktok_token_legacy")
        columns = {row[1] for row in self._conn.execute("PRAGMA table_info(tiktok_token)")}
        if "token_mode" not in columns:
            self._conn.execute("ALTER TABLE tiktok_token ADD COLUMN token_mode TEXT NOT NULL DEFAULT 'live'")
        self._conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS tiktok_token_mode ON tiktok_token(token_mode)")
        self._conn.commit()

    @staticmethod
    def _token_slot(mode: str | None) -> str:
        return "sandbox" if mode == "sandbox" else "live"

    def save_token(self, access_token: str, advertiser_ids: list[str], scope: Any = None, mode: str | None = None) -> None:
        token_mode = self._token_slot(mode or ("sandbox" if scope == "sandbox" else "live"))
        enc = encrypt(self.token_key, access_token)
        self._write(
            "INSERT INTO tiktok_token (access_token_enc, advertiser_ids, scope, obtained_at, token_mode) VALUES (?,?,?,?,?) "
            "ON CONFLICT(token_mode) DO UPDATE SET access_token_enc = excluded.access_token_enc, "
            "advertiser_ids = excluded.advertiser_ids, scope = excluded.scope, obtained_at = excluded.obtained_at",
            (enc, json.dumps(advertiser_ids), json.dumps(scope if token_mode == "live" else "sandbox"), _now(), token_mode),
        )

    def clear_token(self, mode: str | None = None) -> None:
        if mode is None:
            self._write("DELETE FROM tiktok_token")
            return
        self._write("DELETE FROM tiktok_token WHERE token_mode = ?", (self._token_slot(mode),))

    def read_token(self, mode: str | None = None) -> str:
        row = self._one("SELECT access_token_enc FROM tiktok_token WHERE token_mode = ?", (self._token_slot(mode),))
        if not row:
            return ""
        return decrypt(self.token_key, row["access_token_enc"])

    def token_meta(self, mode: str | None = None) -> dict:
        row = self._one(
            "SELECT advertiser_ids, scope, obtained_at, token_mode FROM tiktok_token WHERE token_mode = ?",
            (self._token_slot(mode),),
        )
        if not row:
            return {"connected": False, "token_mode": self._token_slot(mode)}
        return {
            "connected": True,
            "obtained_at": row["obtained_at"],
            "advertiser_ids": json.loads(row["advertiser_ids"] or "[]"),
            "scope": json.loads(row["scope"] or "null"),
            "token_mode": row["token_mode"],
        }

    def token_ciphertext(self, mode: str | None = None) -> str:
        row = self._one(
            "SELECT access_token_enc FROM tiktok_token WHERE token_mode = ?",
            (self._token_slot(mode),),
        )
        return row["access_token_enc"] if row else ""

    def put_state(self, state: str) -> None:
        self._write(
            "INSERT INTO oauth_states (state, created_at, used) VALUES (?,?,0)",
            (state, int(time.time())),
        )

    def consume_state(self, state: str, ttl: int = 900) -> bool:
        row = self._one("SELECT created_at, used FROM oauth_states WHERE state = ?", (state,))
        if not row or row["used"]:
            return False
        if int(time.time()) - int(row["created_at"]) > ttl:
            return False
        self._write("UPDATE oauth_states SET used = 1 WHERE state = ?", (state,))
        return True

    def put_broker_session(self, nonce: str, priv_enc: str) -> None:
        """Khoá ECDH tạm đã mã hoá bằng token_key. Không đưa vào cookie. Xoá phiên quá 15 phút."""
        now = int(time.time())
        self._write("DELETE FROM broker_sessions WHERE created_at < ?", (now - 900,))
        self._write(
            "INSERT INTO broker_sessions (nonce, priv_enc, created_at, used) VALUES (?,?,?,0) "
            "ON CONFLICT(nonce) DO UPDATE SET priv_enc = excluded.priv_enc, created_at = excluded.created_at, used = 0",
            (nonce, priv_enc, now),
        )

    def consume_broker_session(self, nonce: str, ttl: int = 900) -> str:
        """Đánh dấu dùng một lần và trả khoá đã giải. Hết hạn hoặc dùng lại thì chuỗi rỗng."""
        with self._lock:
            row = self._conn.execute(
                "SELECT priv_enc, created_at, used FROM broker_sessions WHERE nonce = ?",
                (nonce,),
            ).fetchone()
            if not row or row["used"]:
                return ""
            if int(time.time()) - int(row["created_at"]) > ttl:
                return ""
            cur = self._conn.execute(
                "UPDATE broker_sessions SET used = 1 WHERE nonce = ? AND used = 0",
                (nonce,),
            )
            self._conn.commit()
            if cur.rowcount != 1:
                return ""
            try:
                return decrypt(self.token_key, row["priv_enc"])
            except Exception:
                return ""

    def broker_session_pending(self, ttl: int = 900) -> bool:
        row = self._one(
            "SELECT 1 AS ok FROM broker_sessions WHERE used = 0 AND created_at > ? LIMIT 1",
            (int(time.time()) - ttl,),
        )
        return row is not None

    def clear_pending_broker_sessions(self) -> None:
        self._write("DELETE FROM broker_sessions WHERE used = 0")

    def _replace(self, write) -> None:
        """DELETE rồi INSERT trong một giao dịch. Giao dịch đang mở thì bỏ, không commit dở."""
        with self._lock:
            if self._conn.in_transaction:
                self._conn.rollback()
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                write()
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def replace_bcs(self, rows: list[dict]) -> None:
        def write() -> None:
            self._conn.execute("DELETE FROM business_centers")
            seen: set[str] = set()
            for row in rows:
                bc_id = str(row["bc_id"])
                if bc_id in seen:
                    continue
                seen.add(bc_id)
                self._conn.execute(
                    "INSERT INTO business_centers (bc_id, name, raw_json, synced_at) VALUES (?,?,?,?)",
                    (bc_id, row.get("name") or row.get("bc_name") or "", json.dumps(row, ensure_ascii=False), _now()),
                )

        self._replace(write)

    def list_bcs(self) -> list[dict]:
        return self._all("SELECT * FROM business_centers ORDER BY name")

    def replace_accounts(self, rows: list[dict]) -> None:
        def write() -> None:
            self._conn.execute("DELETE FROM ad_accounts")
            merged: dict[str, dict] = {}
            for row in rows:
                merged[str(row["advertiser_id"])] = row
            for advertiser_id, row in merged.items():
                self._conn.execute(
                    "INSERT INTO ad_accounts (advertiser_id, bc_id, name, status, currency, balance, raw_json) VALUES (?,?,?,?,?,?,?)",
                    (
                        advertiser_id,
                        str(row.get("bc_id") or ""),
                        row.get("name") or row.get("advertiser_name") or "",
                        row.get("status") or "",
                        row.get("currency") or "",
                        float(row.get("balance") or 0),
                        json.dumps(row, ensure_ascii=False),
                    ),
                )

        self._replace(write)

    def merge_bc_accounts(self, bc_id: str, assets: list[dict]) -> list[str]:
        """Thêm TKQC mới vào BC mà không đụng dữ liệu khác (không xoá TK, pixel, identity).

        Dùng khi TKQC vừa được thêm vào Business Center sau lần Đồng bộ cuối: đọc nhanh danh sách
        TKQC của một BC rồi gộp vào. Trả về advertiser_id mới gặp lần đầu.
        """
        bc = str(bc_id or "").strip()
        if not bc:
            return []
        added: list[str] = []

        def write() -> None:
            known = {str(row[0]) for row in self._conn.execute("SELECT advertiser_id FROM ad_accounts")}
            for asset in assets:
                adv = str(asset.get("advertiser_id") or "").strip()
                if not adv:
                    continue
                if adv not in known:
                    row = {
                        "advertiser_id": adv,
                        "bc_id": bc,
                        "name": str(asset.get("name") or adv),
                        "status": str(asset.get("status") or ""),
                        "currency": str(asset.get("currency") or ""),
                        "balance": asset.get("balance") or 0,
                    }
                    self._conn.execute(
                        "INSERT INTO ad_accounts (advertiser_id, bc_id, name, status, currency, balance, raw_json) VALUES (?,?,?,?,?,?,?)",
                        (adv, bc, row["name"], row["status"], row["currency"], float(row["balance"] or 0), json.dumps(row, ensure_ascii=False)),
                    )
                    known.add(adv)
                    added.append(adv)
                else:
                    self._conn.execute(
                        "UPDATE ad_accounts SET bc_id = ? WHERE advertiser_id = ? AND COALESCE(bc_id, '') = ''",
                        (bc, adv),
                    )
                self._conn.execute(
                    "INSERT OR IGNORE INTO bc_account_links (bc_id, advertiser_id, advertiser_role) VALUES (?,?,?)",
                    (bc, adv, str(asset.get("advertiser_role") or "")),
                )

        self._replace(write)
        return added

    def apply_bc_links(self, plan: dict[str, list[dict] | None], keep_bc_ids: set[str]) -> None:
        """Thay link của từng BC. None giữ link cũ. Danh sách rỗng xoá link BC đó. BC không còn trong keep thì bỏ."""

        def write() -> None:
            if keep_bc_ids:
                marks = ",".join("?" for _ in keep_bc_ids)
                self._conn.execute(
                    f"DELETE FROM bc_account_links WHERE bc_id NOT IN ({marks})",
                    tuple(keep_bc_ids),
                )
            else:
                self._conn.execute("DELETE FROM bc_account_links")
            for bc_id, rows in plan.items():
                if rows is None:
                    continue
                self._conn.execute("DELETE FROM bc_account_links WHERE bc_id = ?", (str(bc_id),))
                seen: set[str] = set()
                for row in rows:
                    adv = str(row.get("advertiser_id") or "").strip()
                    if not adv or adv in seen:
                        continue
                    seen.add(adv)
                    self._conn.execute(
                        "INSERT INTO bc_account_links (bc_id, advertiser_id, advertiser_role) VALUES (?,?,?)",
                        (str(bc_id), adv, str(row.get("advertiser_role") or row.get("role") or "")),
                    )
            linked: dict[str, set[str]] = {}
            for adv, bc in self._conn.execute("SELECT advertiser_id, bc_id FROM bc_account_links"):
                linked.setdefault(str(adv), set()).add(str(bc))
            known = {str(item) for item in keep_bc_ids}
            if not known:
                known = {str(row[0]) for row in self._conn.execute("SELECT bc_id FROM business_centers")}
            failed = {str(bc) for bc, rows in plan.items() if rows is None}
            for advertiser_id, bc_id, raw in self._conn.execute("SELECT advertiser_id, bc_id, raw_json FROM ad_accounts"):
                adv = str(advertiser_id)
                current = str(bc_id or "").strip()
                membership = linked.get(adv) or set()
                if membership:
                    chosen = current if current in membership else sorted(membership)[0]
                    if chosen != current:
                        self._conn.execute("UPDATE ad_accounts SET bc_id = ? WHERE advertiser_id = ?", (chosen, adv))
                    continue
                owner = ""
                try:
                    owner = str((json.loads(raw or "{}") or {}).get("owner_bc_id") or "").strip()
                except json.JSONDecodeError:
                    owner = ""
                if owner:
                    if owner in known:
                        self._conn.execute(
                            "INSERT OR IGNORE INTO bc_account_links (bc_id, advertiser_id, advertiser_role) VALUES (?,?,?)",
                            (owner, adv, "owner"),
                        )
                    self._conn.execute("UPDATE ad_accounts SET bc_id = ? WHERE advertiser_id = ?", (owner, adv))
                    continue
                if current and current in failed:
                    if current in known:
                        self._conn.execute(
                            "INSERT OR IGNORE INTO bc_account_links (bc_id, advertiser_id, advertiser_role) VALUES (?,?,?)",
                            (current, adv, "unknown"),
                        )
                    continue
                if current:
                    self._conn.execute("UPDATE ad_accounts SET bc_id = '' WHERE advertiser_id = ?", (adv,))

        self._replace(write)

    def list_accounts(self) -> list[dict]:
        rows = self._all("SELECT * FROM ad_accounts ORDER BY name")
        links = self._all("SELECT bc_id, advertiser_id, advertiser_role FROM bc_account_links ORDER BY bc_id")
        names = {row["bc_id"]: row.get("name") or "" for row in self.list_bcs()}
        by_adv: dict[str, list[dict]] = {}
        for link in links:
            by_adv.setdefault(str(link["advertiser_id"]), []).append(link)
        for row in rows:
            memberships = by_adv.get(str(row["advertiser_id"])) or []
            if not memberships and str(row.get("bc_id") or "").strip():
                memberships = [{"bc_id": str(row["bc_id"]), "advertiser_role": ""}]
            row["bc_ids"] = [str(item["bc_id"]) for item in memberships if str(item.get("bc_id") or "")]
            row["bc_roles"] = {str(item["bc_id"]): str(item.get("advertiser_role") or "") for item in memberships}
            row["bc_name"] = ", ".join((names.get(bc_id) or bc_id) for bc_id in row["bc_ids"])
        return rows

    def replace_pixels(self, rows: list[dict]) -> None:
        merged: dict[str, dict] = {}
        for row in rows:
            pixel_id = str(row.get("pixel_id") or row.get("pixel_code") or "")
            if not pixel_id:
                continue
            links = {str(item) for item in (row.get("linked_advertiser_ids") or []) if str(item)}
            if row.get("advertiser_id"):
                links.add(str(row["advertiser_id"]))
            if pixel_id in merged:
                prev = merged[pixel_id]
                prev["linked_advertiser_ids"] = sorted(set(prev.get("linked_advertiser_ids") or []) | links)
                if row.get("events"):
                    prev["events"] = row["events"]
                continue
            item = dict(row)
            item["linked_advertiser_ids"] = sorted(links)
            item["events"] = row.get("events") or []
            merged[pixel_id] = item
        def write() -> None:
            self._conn.execute("DELETE FROM pixels")
            for pixel_id, row in merged.items():
                self._conn.execute(
                    "INSERT INTO pixels (pixel_id, bc_id, advertiser_id, name, pixel_code, raw_json) VALUES (?,?,?,?,?,?)",
                    (
                        pixel_id,
                        str(row.get("bc_id") or ""),
                        str(row.get("advertiser_id") or ""),
                        row.get("pixel_name") or row.get("name") or "",
                        row.get("pixel_code") or "",
                        json.dumps(row, ensure_ascii=False),
                    ),
                )

        self._replace(write)

    def list_pixels(self) -> list[dict]:
        rows = self._all("SELECT * FROM pixels ORDER BY name")
        for row in rows:
            raw = json.loads(row.get("raw_json") or "{}")
            row["events"] = raw.get("events") or []
            row["linked_advertiser_ids"] = raw.get("linked_advertiser_ids") or ([row["advertiser_id"]] if row.get("advertiser_id") else [])
            row["name"] = row.get("name") or raw.get("pixel_name") or raw.get("name") or ""
        return rows

    def replace_identities(self, rows: list[dict]) -> None:
        def write() -> None:
            self._conn.execute("DELETE FROM identities")
            merged: dict[tuple[str, str], dict] = {}
            for row in rows:
                key = (str(row["identity_id"]), str(row.get("advertiser_id") or ""))
                merged[key] = row
            for (identity_id, advertiser_id), row in merged.items():
                self._conn.execute(
                    "INSERT INTO identities (identity_id, advertiser_id, identity_type, display_name, raw_json) VALUES (?,?,?,?,?)",
                    (
                        identity_id,
                        advertiser_id,
                        row.get("identity_type") or "",
                        row.get("display_name") or "",
                        json.dumps(row, ensure_ascii=False),
                    ),
                )

        self._replace(write)

    def list_identities(self, advertiser_id: str = "") -> list[dict]:
        if advertiser_id:
            rows = self._all("SELECT * FROM identities WHERE advertiser_id = ?", (advertiser_id,))
        else:
            rows = self._all("SELECT * FROM identities")
        for row in rows:
            raw = row.get("raw_json") or ""
            try:
                parsed = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                parsed = {}
            if isinstance(parsed, dict):
                if not row.get("identity_authorized_bc_id"):
                    row["identity_authorized_bc_id"] = parsed.get("identity_authorized_bc_id") or ""
                if "can_push_video" not in row and "can_push_video" in parsed:
                    row["can_push_video"] = parsed.get("can_push_video")
        return rows

    def replace_members(self, bc_id: str, rows: list[dict]) -> None:
        def write() -> None:
            self._conn.execute("DELETE FROM bc_members WHERE bc_id = ?", (bc_id,))
            seen: set[str] = set()
            for row in rows:
                if not isinstance(row, dict):
                    raise TypeError("Thành viên BC không phải object")
                key = str(row.get("user_id") or row.get("user_email") or row.get("email") or "")
                if key and key in seen:
                    continue
                if key:
                    seen.add(key)
                self._conn.execute(
                    "INSERT INTO bc_members (bc_id, email, user_role, user_id, raw_json) VALUES (?,?,?,?,?)",
                    (
                        bc_id,
                        str(row.get("user_email") or row.get("email") or ""),
                        row.get("user_role") or "",
                        str(row.get("user_id") or ""),
                        json.dumps(row, ensure_ascii=False),
                    ),
                )

        self._replace(write)

    def add_member(self, bc_id: str, email: str, user_role: str, user_id: str) -> None:
        self._write(
            "INSERT INTO bc_members (bc_id, email, user_role, user_id, raw_json) VALUES (?,?,?,?,?)",
            (bc_id, email, user_role, user_id, json.dumps({"email": email, "user_role": user_role, "user_id": user_id})),
        )

    def list_members(self, bc_id: str = "") -> list[dict]:
        if bc_id:
            return self._all("SELECT * FROM bc_members WHERE bc_id = ? ORDER BY id DESC", (bc_id,))
        return self._all("SELECT * FROM bc_members ORDER BY id DESC")

    def add_media(self, filename: str, size: int, path: str, video_id: str = "", kind: str = "video", owner: str = "", content_hash: str = "") -> int:
        return self._write(
            "INSERT INTO media (filename, size, path, video_id, kind, created_at, owner_email, content_hash) VALUES (?,?,?,?,?,?,?,?)",
            (filename, int(size or 0), path, video_id or "", kind, _now(), (owner or "").strip().lower(), content_hash or ""),
        )

    def find_media_by_hash(self, content_hash: str, owner: str = "") -> dict | None:
        if not content_hash:
            return None
        return self._one(
            "SELECT * FROM media WHERE content_hash = ? AND lower(owner_email) = ? ORDER BY id LIMIT 1",
            (content_hash, (owner or "").strip().lower()),
        )

    def media_is_referenced(self, media_id: int) -> str:
        """Câu chặn xoá. Rỗng nếu xoá được. Không nêu tên mẫu của người khác."""
        token = str(int(media_id))
        row = self.get_media(media_id) or {}
        video_ids = {str(row.get("video_id") or "")} - {""}
        for binding in self._all("SELECT video_id FROM media_videos WHERE media_id = ?", (int(media_id),)):
            if binding.get("video_id"):
                video_ids.add(str(binding["video_id"]))

        def mentioned(raw: str) -> bool:
            try:
                data = json.loads(raw or "{}")
            except json.JSONDecodeError:
                return False

            def walk(node) -> bool:
                if isinstance(node, dict):
                    if str(node.get("media_id") or "") == token:
                        return True
                    if video_ids and str(node.get("video_id") or "") in video_ids:
                        return True
                    videos = node.get("videos")
                    if isinstance(videos, list) and token in {str(item) for item in videos}:
                        return True
                    return any(walk(value) for value in node.values())
                if isinstance(node, list):
                    return any(walk(item) for item in node)
                return False

            return walk(data)

        for item in self._all("SELECT spec_json FROM templates"):
            if mentioned(item.get("spec_json") or ""):
                return "File đang được một mẫu dùng. Gỡ file khỏi mẫu rồi xoá lại."
        for item in self._all("SELECT spec_json FROM wizard_drafts"):
            if mentioned(item.get("spec_json") or ""):
                return "File đang được một bản nháp dùng. Gỡ video khỏi bản nháp rồi xoá lại."
        finished_without_video = False
        for item in self._all("SELECT id, status, spec_json FROM jobs"):
            if not mentioned(item.get("spec_json") or ""):
                continue
            if item.get("status") in ("queued", "running"):
                return "File đang được một lượt chạy dùng. Đợi lượt chạy kết thúc rồi xoá lại."
            if not video_ids:
                finished_without_video = True
        if finished_without_video:
            return "File đang được một lượt chạy đã xong dùng, nhưng chưa có video trên TikTok. Hãy gỡ video khỏi lượt đó rồi xoá lại."
        return ""

    def list_media(self, kind: str = "") -> list[dict]:
        if kind:
            return self._all("SELECT * FROM media WHERE kind = ? ORDER BY id DESC", (kind,))
        return self._all("SELECT * FROM media ORDER BY id DESC")

    def get_media(self, media_id: int) -> dict | None:
        return self._one("SELECT * FROM media WHERE id = ?", (int(media_id),))

    def delete_media(self, media_id: int) -> None:
        self._write("DELETE FROM media_videos WHERE media_id = ?", (int(media_id),))
        self._write("DELETE FROM media WHERE id = ?", (int(media_id),))

    def save_media_video(self, media_id: int, advertiser_id: str, video_id: str) -> None:
        self._write(
            "INSERT INTO media_videos (media_id, advertiser_id, video_id) VALUES (?,?,?) "
            "ON CONFLICT(media_id, advertiser_id) DO UPDATE SET video_id = excluded.video_id",
            (int(media_id), str(advertiser_id), video_id),
        )

    def save_identity(self, row: dict) -> None:
        self._write(
            "INSERT INTO identities (identity_id, advertiser_id, identity_type, display_name, raw_json) VALUES (?,?,?,?,?) "
            "ON CONFLICT(identity_id, advertiser_id) DO UPDATE SET advertiser_id = excluded.advertiser_id, "
            "identity_type = excluded.identity_type, display_name = excluded.display_name, raw_json = excluded.raw_json",
            (
                str(row["identity_id"]),
                str(row.get("advertiser_id") or ""),
                row.get("identity_type") or "",
                row.get("display_name") or "",
                json.dumps(row, ensure_ascii=False),
            ),
        )

    def get_media_cover(self, cache_key: str, advertiser_id: str) -> str:
        row = self._one(
            "SELECT image_id FROM media_covers WHERE cache_key = ? AND advertiser_id = ?",
            (str(cache_key), str(advertiser_id)),
        )
        return str(row["image_id"]) if row and row.get("image_id") else ""

    def save_media_cover(self, cache_key: str, advertiser_id: str, image_id: str) -> None:
        self._write(
            "INSERT INTO media_covers (cache_key, advertiser_id, image_id) VALUES (?,?,?) "
            "ON CONFLICT(cache_key, advertiser_id) DO UPDATE SET image_id = excluded.image_id",
            (str(cache_key), str(advertiser_id), str(image_id)),
        )

    def get_media_video(self, media_id: int, advertiser_id: str) -> str:
        row = self._one(
            "SELECT video_id FROM media_videos WHERE media_id = ? AND advertiser_id = ?",
            (int(media_id), str(advertiser_id)),
        )
        return str(row["video_id"]) if row and row.get("video_id") else ""

    def save_video_binding(self, source_video_id: str, advertiser_id: str, video_id: str) -> None:
        self._write(
            "INSERT INTO video_bindings (source_video_id, advertiser_id, video_id) VALUES (?,?,?) "
            "ON CONFLICT(source_video_id, advertiser_id) DO UPDATE SET video_id = excluded.video_id",
            (str(source_video_id), str(advertiser_id), video_id),
        )

    def get_video_binding(self, source_video_id: str, advertiser_id: str) -> str:
        row = self._one(
            "SELECT video_id FROM video_bindings WHERE source_video_id = ? AND advertiser_id = ?",
            (str(source_video_id), str(advertiser_id)),
        )
        return str(row["video_id"]) if row and row.get("video_id") else ""

    def save_template(self, name: str, spec: dict) -> int:
        now = _now()
        return self._write(
            "INSERT INTO templates (name, spec_json, created_at, updated_at) VALUES (?,?,?,?)",
            (name, json.dumps(spec, ensure_ascii=False), now, now),
        )

    def update_template(self, template_id: int, name: str, spec: dict) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE templates SET name = ?, spec_json = ?, updated_at = ? WHERE id = ?",
                (name, json.dumps(spec, ensure_ascii=False), _now(), int(template_id)),
            )
            self._conn.commit()
            return cur.rowcount == 1

    def release_job_claims(self, version_id: str, job_id: int) -> None:
        """Huỷ khi claim còn pending: chuyển sang unknown, không bao giờ failed khi request còn có thể đang bay."""
        if not version_id:
            return
        rows = self._all(
            "SELECT advertiser_id FROM launch_claims WHERE version_id = ? AND job_id = ? AND status = 'pending'",
            (version_id, int(job_id)),
        )
        now = _now_precise()
        for row in rows:
            self._write(
                "UPDATE launch_claims SET status = 'unknown', updated_at = ? WHERE version_id = ? AND advertiser_id = ? AND job_id = ? AND status = 'pending'",
                (now, version_id, str(row["advertiser_id"]), int(job_id)),
            )
            self._write(
                "DELETE FROM settings WHERE key = ?",
                (f"launched_account:{version_id}:{row['advertiser_id']}",),
            )

    def list_templates(self) -> list[dict]:
        rows = self._all("SELECT * FROM templates ORDER BY id DESC")
        for row in rows:
            row["spec"] = json.loads(row["spec_json"])
        return rows

    def get_template(self, template_id: int) -> dict | None:
        row = self._one("SELECT * FROM templates WHERE id = ?", (template_id,))
        if row:
            row["spec"] = json.loads(row["spec_json"])
        return row

    def delete_template(self, template_id: int) -> None:
        self._write("DELETE FROM templates WHERE id = ?", (template_id,))

    def create_job(self, name: str, spec: dict, items: list[dict], dry_run: bool, template_id: int | None = None, launch_version: str = "", name_version: str = "") -> int:
        now = _now()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO jobs (name, template_id, spec_json, dry_run, status, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                (name, template_id, json.dumps(spec, ensure_ascii=False), 1 if dry_run else 0, "queued", now, now),
            )
            job_id = int(cur.lastrowid or 0)
            seen_advertisers: set[str] = set()
            for item in items:
                advertiser_id = str(item.get("advertiser_id") or "").strip()
                if not advertiser_id or advertiser_id in seen_advertisers:
                    continue
                seen_advertisers.add(advertiser_id)
                self._conn.execute(
                    "INSERT INTO job_items (job_id, advertiser_id, overrides_json, status, attempts, updated_at) VALUES (?,?,?,?,0,?)",
                    (job_id, advertiser_id, json.dumps(item.get("overrides") or {}, ensure_ascii=False), "pending", now),
                )
            if name_version:
                self._conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (f"job_draft:{job_id}", name_version),
                )
            if launch_version:
                self._conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (f"job_version:{job_id}", launch_version),
                )
                current = self._conn.execute("SELECT value FROM settings WHERE key = ?", (f"launched:{launch_version}",)).fetchone()
                current_value = current["value"] if current else ""
                if not current_value or str(current_value).startswith("pending"):
                    self._conn.execute(
                        "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (f"launched:{launch_version}", str(job_id)),
                    )
            self._conn.commit()
        return job_id

    def list_jobs(self) -> list[dict]:
        rows = self._all("SELECT * FROM jobs ORDER BY id DESC")
        for row in rows:
            counts = self._one(
                "SELECT COUNT(*) AS n, SUM(CASE WHEN status = 'success' THEN 1 ELSE 0 END) AS ok, "
                "SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS bad FROM job_items WHERE job_id = ?",
                (row["id"],),
            )
            row["total"] = int(counts["n"] or 0)
            row["success_count"] = int(counts["ok"] or 0)
            row["failed_count"] = int(counts["bad"] or 0)
            row["dry_run"] = bool(row["dry_run"])
        return rows

    def get_job(self, job_id: int) -> dict | None:
        row = self._one("SELECT * FROM jobs WHERE id = ?", (job_id,))
        if not row:
            return None
        row["spec"] = json.loads(row["spec_json"])
        row["dry_run"] = bool(row["dry_run"])
        row["items"] = self.job_items(job_id)
        return row

    def job_items(self, job_id: int) -> list[dict]:
        rows = self._all("SELECT * FROM job_items WHERE job_id = ? ORDER BY id", (job_id,))
        for row in rows:
            row["overrides"] = json.loads(row["overrides_json"] or "{}")
            row["result"] = json.loads(row["result_json"]) if row["result_json"] else None
        return rows

    def update_job_status(self, job_id: int, status: str) -> None:
        self._write("UPDATE jobs SET status = ?, updated_at = ? WHERE id = ?", (status, _now(), job_id))

    def update_item(self, item_id: int, status: str, error: str | None = None, result: dict | None = None, bump: bool = False, touch_result: bool = True) -> None:
        result_json = json.dumps(result, ensure_ascii=False) if result is not None else None
        if not touch_result:
            if bump:
                self._write(
                    "UPDATE job_items SET status = ?, error = ?, attempts = attempts + 1, updated_at = ? WHERE id = ?",
                    (status, error, _now(), item_id),
                )
            else:
                self._write(
                    "UPDATE job_items SET status = ?, error = ?, updated_at = ? WHERE id = ?",
                    (status, error, _now(), item_id),
                )
            return
        if bump:
            self._write(
                "UPDATE job_items SET status = ?, error = ?, result_json = ?, attempts = attempts + 1, updated_at = ? WHERE id = ?",
                (status, error, result_json, _now(), item_id),
            )
        else:
            self._write(
                "UPDATE job_items SET status = ?, error = ?, result_json = ?, updated_at = ? WHERE id = ?",
                (status, error, result_json, _now(), item_id),
            )

    def delete_job(self, job_id: int) -> None:
        self._write("DELETE FROM job_items WHERE job_id = ?", (job_id,))
        self._write("DELETE FROM jobs WHERE id = ?", (job_id,))

    def unfinished_jobs(self) -> list[dict]:
        return self._all(
            "SELECT id FROM jobs WHERE status IN ('queued', 'running') "
            "UNION SELECT DISTINCT job_id FROM job_items WHERE status IN ('pending', 'running') "
            "ORDER BY id"
        )

    def launch_work_active(self) -> bool:
        """Job, item hoặc claim đang chạy, đang bay, hoặc TikTok còn xử lý request."""
        row = self._one(
            "SELECT 1 AS found FROM jobs WHERE status IN ('running', 'queued') "
            "UNION ALL SELECT 1 FROM job_items WHERE status = 'running' "
            "UNION ALL SELECT 1 FROM job_items WHERE status = 'pending' AND result_json LIKE '%\"in_progress\": true%' "
            "UNION ALL SELECT 1 FROM launch_claims WHERE COALESCE(inflight_job, 0) != 0 "
            "UNION ALL SELECT 1 FROM late_reconcile WHERE COALESCE(arm_enable, 0) = 1 "
            "LIMIT 1"
        )
        if row:
            return True
        return self.get_setting("stop_all_active") == "1"

    def interrupt_running(self) -> None:
        self._write("UPDATE job_items SET status = 'pending', updated_at = ? WHERE status = 'running'", (_now(),))
        self._write("UPDATE jobs SET status = 'queued', updated_at = ? WHERE status = 'running'", (_now(),))

    def add_rule(self, data: dict) -> int:
        return self._write(
            "INSERT INTO monitor_rules (name, metric, threshold, action, action_percent, mode, enabled, advertiser_id) VALUES (?,?,?,?,?,?,1,?)",
            (
                data["name"],
                data["metric"],
                float(data["threshold"]),
                data["action"],
                float(data.get("action_percent") or 10),
                data["mode"],
                data.get("advertiser_id") or "",
            ),
        )

    def list_rules(self) -> list[dict]:
        return self._all("SELECT * FROM monitor_rules ORDER BY id DESC")

    def add_action(self, data: dict) -> int:
        return self._write(
            "INSERT INTO monitor_actions (rule_id, advertiser_id, status, mode, summary, diagnosis, payload_json, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (
                data.get("rule_id"),
                data.get("advertiser_id"),
                data["status"],
                data.get("mode"),
                data.get("summary"),
                data.get("diagnosis"),
                json.dumps(data.get("payload") or {}, ensure_ascii=False),
                _now(),
            ),
        )

    def list_actions(self, limit: int = 100) -> list[dict]:
        return self._all("SELECT * FROM monitor_actions ORDER BY id DESC LIMIT ?", (limit,))

    def get_action(self, action_id: int) -> dict | None:
        row = self._one("SELECT * FROM monitor_actions WHERE id = ?", (action_id,))
        if row and row.get("payload_json"):
            row["payload"] = json.loads(row["payload_json"])
        return row

    def update_action(self, action_id: int, status: str, summary: str | None = None) -> None:
        if summary is None:
            self._write("UPDATE monitor_actions SET status = ? WHERE id = ?", (status, action_id))
        else:
            self._write("UPDATE monitor_actions SET status = ?, summary = ? WHERE id = ?", (status, summary, action_id))

    def recent_action_count(self, seconds: int) -> int:
        # created_at is local strftime; compare in Python for portability
        rows = self._all("SELECT created_at, status FROM monitor_actions ORDER BY id DESC LIMIT 200")
        cutoff = time.time() - seconds
        count = 0
        for row in rows:
            if row["status"] not in ("executed", "pending"):
                continue
            try:
                ts = time.mktime(time.strptime(row["created_at"], "%Y-%m-%d %H:%M:%S"))
            except Exception:
                continue
            if ts >= cutoff:
                count += 1
        return count

    def budget_change_pct_24h(self) -> float:
        rows = self._all("SELECT payload_json, created_at, status FROM monitor_actions ORDER BY id DESC LIMIT 300")
        cutoff = time.time() - 86400
        total = 0.0
        for row in rows:
            if row["status"] != "executed":
                continue
            try:
                ts = time.mktime(time.strptime(row["created_at"], "%Y-%m-%d %H:%M:%S"))
            except Exception:
                continue
            if ts < cutoff:
                continue
            payload = json.loads(row["payload_json"] or "{}")
            total += abs(float(payload.get("percent") or 0))
        return total
