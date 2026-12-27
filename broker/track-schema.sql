-- D1 riêng của Worker adflow-track (binding TRACK_DB). Không dùng chung với adflow-licenses.
CREATE TABLE IF NOT EXISTS workspaces (
  id TEXT PRIMARY KEY,                -- tên trong TRACK_INSTALLATIONS
  postback_key TEXT NOT NULL UNIQUE,
  pixel_code TEXT NOT NULL DEFAULT '',
  token_enc TEXT NOT NULL DEFAULT ''  -- token Events API, AES-GCM bằng TRACK_KEY
);
CREATE TABLE IF NOT EXISTS links (
  slug TEXT PRIMARY KEY,
  ws TEXT NOT NULL,
  name TEXT NOT NULL,
  target_url TEXT NOT NULL,           -- có {click_id}
  active INTEGER NOT NULL DEFAULT 1,
  created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS clicks (
  id TEXT PRIMARY KEY,
  ws TEXT NOT NULL,
  slug TEXT NOT NULL,
  ts INTEGER NOT NULL,
  ttclid TEXT NOT NULL,
  campaign_id TEXT NOT NULL,
  adgroup_id TEXT NOT NULL,
  creative_id TEXT NOT NULL,
  ip TEXT NOT NULL,                   -- xoá sau PII_DAYS ngày
  ua TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS clicks_ws_ts ON clicks (ws, ts);
CREATE INDEX IF NOT EXISTS clicks_pii ON clicks (ts) WHERE ip <> '';
CREATE TABLE IF NOT EXISTS conversions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ws TEXT NOT NULL,
  txid TEXT NOT NULL,
  click_id TEXT NOT NULL,
  status TEXT NOT NULL,               -- pending | approved | rejected
  payout REAL,                        -- NULL = network không gửi hoặc gửi sai dạng
  currency TEXT NOT NULL,             -- '' = network không gửi
  ts INTEGER NOT NULL,
  send_state TEXT NOT NULL,           -- queued | sent | failed | skipped
  attempts INTEGER NOT NULL DEFAULT 0,
  next_at INTEGER NOT NULL DEFAULT 0,
  last_error TEXT NOT NULL DEFAULT '',
  UNIQUE (ws, txid)
);
CREATE INDEX IF NOT EXISTS conversions_click ON conversions (ws, click_id);
CREATE INDEX IF NOT EXISTS conversions_queue ON conversions (next_at) WHERE send_state = 'queued';
