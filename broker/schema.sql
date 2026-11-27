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
