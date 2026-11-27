-- D1 database: adflow-licenses  (binding LICENSE_DB)
CREATE TABLE IF NOT EXISTS license_keys (
  key TEXT PRIMARY KEY,               -- ADFLOW-XXXX-XXXX-XXXX
  tier TEXT NOT NULL DEFAULT 'pro',   -- basic | pro | agency | ai
  days INTEGER NOT NULL DEFAULT 30,   -- số ngày dùng, tính từ lúc kích hoạt
  customer TEXT,                      -- tên khách (tuỳ chọn)
  email TEXT,                         -- email khách nhập lúc kích hoạt
  max_accounts INTEGER,               -- NULL = theo gói
  installation_id TEXT,               -- máy đã kích hoạt (NULL = chưa dùng)
  activated_at INTEGER,
  exp INTEGER,
  revoked INTEGER NOT NULL DEFAULT 0,
  note TEXT,
  created_at INTEGER NOT NULL DEFAULT (unixepoch())
);

-- Tài khoản online: khách tự đăng ký trên web, người bán cấp gói ở /admin, app đăng nhập bằng email + mật khẩu.
CREATE TABLE IF NOT EXISTS accounts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  email TEXT NOT NULL UNIQUE,
  pass_hash TEXT NOT NULL,            -- pbkdf2-sha256$iter$salt$hash
  name TEXT,
  phone TEXT,
  tier TEXT,                          -- NULL = chưa có gói
  exp INTEGER,                        -- hạn gói (unix), 0 = không hết hạn
  max_devices INTEGER NOT NULL DEFAULT 1,
  disabled INTEGER NOT NULL DEFAULT 0,
  note TEXT,
  created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS account_devices (
  account_id INTEGER NOT NULL,
  installation_id TEXT NOT NULL,
  label TEXT,
  refresh_hash TEXT,                  -- sha256 của refresh token (app giữ token, server chỉ giữ hash)
  first_seen INTEGER NOT NULL,
  last_seen INTEGER NOT NULL,
  PRIMARY KEY (account_id, installation_id)
);
CREATE TABLE IF NOT EXISTS web_sessions (
  token_hash TEXT PRIMARY KEY,
  kind TEXT NOT NULL,                 -- user | admin
  account_id INTEGER NOT NULL,
  exp INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS admins (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  email TEXT NOT NULL UNIQUE,
  pass_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS app_reports (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at INTEGER NOT NULL,
  installation_id TEXT NOT NULL,
  email TEXT,
  version TEXT,
  note TEXT,
  body TEXT
);
CREATE TABLE IF NOT EXISTS app_settings (
  key TEXT PRIMARY KEY,
  value TEXT
);
