// src/codec.ts
function source(data) {
  const buffer = new ArrayBuffer(data.byteLength);
  new Uint8Array(buffer).set(data);
  return buffer;
}
function utf8(text) {
  return new TextEncoder().encode(text);
}
function b64uEncode(data) {
  let binary = "";
  for (let i = 0; i < data.length; i++) binary += String.fromCharCode(data[i]);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}
function b64uDecode(text) {
  const pad = "=".repeat((4 - text.length % 4) % 4);
  const binary = atob(text.replace(/-/g, "+").replace(/_/g, "/") + pad);
  const out = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) out[i] = binary.charCodeAt(i);
  return out;
}
function b64Encode(data) {
  let binary = "";
  for (let i = 0; i < data.length; i++) binary += String.fromCharCode(data[i]);
  return btoa(binary);
}
function b64Decode(text) {
  const binary = atob(text);
  const out = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) out[i] = binary.charCodeAt(i);
  return out;
}
function pemToDer(pem) {
  const body = pem.replace(/-----[^-]+-----/g, "").replace(/\s+/g, "");
  if (!body) throw new Error("empty pem");
  return b64Decode(body);
}
function canonical(value) {
  if (value === null || typeof value !== "object") return JSON.stringify(value);
  if (Array.isArray(value)) return "[" + value.map((item) => canonical(item)).join(",") + "]";
  const record = value;
  const keys = Object.keys(record).sort();
  return "{" + keys.map((key) => JSON.stringify(key) + ":" + canonical(record[key])).join(",") + "}";
}
async function sha256Hex(text) {
  const digest = await crypto.subtle.digest("SHA-256", source(utf8(text)));
  return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}
function redact(message, secrets) {
  let text = String(message || "");
  text = text.replace(/https?:\/\/\S+/gi, "");
  const hidden = secrets.filter((item) => item && item.length >= 6).sort((a, b) => b.length - a.length);
  for (const secret of hidden) text = text.split(secret).join("");
  return text.replace(/\s+/g, " ").trim().slice(0, 300);
}

// src/license.ts
var TIER_FEATURES = {
  basic: ["oauth", "accounts", "bulk", "wizard"],
  pro: ["oauth", "accounts", "bulk", "wizard", "templates", "unlimited_accounts"],
  agency: ["oauth", "accounts", "bulk", "wizard", "templates", "unlimited_accounts", "asset_share", "roles"],
  ai: ["oauth", "accounts", "bulk", "wizard", "templates", "unlimited_accounts", "asset_share", "roles", "monitor"]
};
var cachedKey = null;
var cachedPem = "";
async function publicKey(pem) {
  if (!pem || !pem.includes("BEGIN")) return null;
  if (cachedKey && cachedPem === pem) return cachedKey;
  try {
    const key = await crypto.subtle.importKey("spki", source(pemToDer(pem)), { name: "Ed25519" }, false, ["verify"]);
    cachedKey = key;
    cachedPem = pem;
    return key;
  } catch {
    return null;
  }
}
function parseRevoked(raw) {
  try {
    const parsed = JSON.parse(raw || "[]");
    if (!Array.isArray(parsed)) return null;
    return new Set(parsed.map((item) => String(item).toLowerCase()));
  } catch {
    return null;
  }
}
function hasOauth(payload) {
  const tier = String(payload.tier || "");
  const listed = Array.isArray(payload.features) ? payload.features.map((item) => String(item)) : [];
  const fromTier = TIER_FEATURES[tier] || [];
  const features = /* @__PURE__ */ new Set([...fromTier, ...listed]);
  return features.has("oauth");
}
async function verifyLicense(token, pem, iid, revokedRaw, now2 = Math.floor(Date.now() / 1e3)) {
  const parts = String(token || "").trim().split(".");
  if (parts.length !== 3 || parts[0] !== "adflow1") return { ok: false, reason: "format" };
  const key = await publicKey(pem);
  if (!key) return { ok: false, reason: "key" };
  let body;
  let signature;
  try {
    body = b64uDecode(parts[1]);
    signature = b64uDecode(parts[2]);
  } catch {
    return { ok: false, reason: "format" };
  }
  let verified = false;
  try {
    verified = await crypto.subtle.verify("Ed25519", key, source(signature), source(body));
  } catch {
    verified = false;
  }
  if (!verified) return { ok: false, reason: "signature" };
  let payload;
  try {
    const parsed = JSON.parse(new TextDecoder().decode(body));
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return { ok: false, reason: "format" };
    payload = parsed;
  } catch {
    return { ok: false, reason: "format" };
  }
  const exp = Number(payload.exp || 0);
  if (exp && exp < now2) return { ok: false, reason: "expired" };
  const bound = String(payload.installation_id || "");
  if (!bound || bound !== iid) return { ok: false, reason: "installation" };
  if (!hasOauth(payload)) return { ok: false, reason: "feature" };
  const revoked = parseRevoked(revokedRaw);
  if (!revoked) return { ok: false, reason: "revoked" };
  const hash = await sha256Hex(String(token).trim());
  if (revoked.has(hash)) return { ok: false, reason: "revoked" };
  return { ok: true, payload, hash };
}
async function signLicense(payload, pkcs8) {
  const key = await crypto.subtle.importKey("pkcs8", source(pkcs8), { name: "Ed25519" }, false, ["sign"]);
  const body = utf8(canonical(payload));
  const signature = new Uint8Array(await crypto.subtle.sign("Ed25519", key, source(body)));
  return `adflow1.${b64uEncode(body)}.${b64uEncode(signature)}`;
}

// src/activate.ts
var KEY_RE = /^ADFLOW(-[A-HJ-NP-Z2-9]{4}){3}$/;
var IID_RE = /^[0-9a-f]{32}$/;
var EMAIL_RE = /^[^\s@<>"',;]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$/;
function normalizeEmail(raw) {
  const email = String(raw ?? "").trim().toLowerCase();
  return email.length <= 254 && EMAIL_RE.test(email) ? email : "";
}
var TIER_ACCOUNT_CAP = { basic: 5, pro: 0, agency: 0, ai: 0 };
function normalizeKey(raw) {
  return String(raw || "").toUpperCase().replace(/[‐-―]/g, "-").replace(/[\s_]+/g, "");
}
var readyFor = "";
async function licenseKey(env) {
  const raw = (env.LICENSE_SIGNING_KEY || "").trim();
  if (!raw) return null;
  let der;
  try {
    der = raw.includes("BEGIN") ? pemToDer(raw) : b64Decode(raw);
  } catch {
    return null;
  }
  if (readyFor === raw) return der;
  try {
    await crypto.subtle.importKey("pkcs8", source(der), { name: "Ed25519" }, false, ["sign"]);
    readyFor = raw;
    return der;
  } catch {
    return null;
  }
}
async function readRow(db2, key) {
  return await db2.prepare("SELECT * FROM license_keys WHERE key = ?").bind(key).first();
}
async function activate(env, rawKey, iid, rawEmail = "", now2 = Math.floor(Date.now() / 1e3)) {
  const key = normalizeKey(rawKey);
  if (!KEY_RE.test(key)) return { ok: false, error: "key_format", status: 400 };
  if (!IID_RE.test(iid)) return { ok: false, error: "bad_request", status: 400 };
  const email = normalizeEmail(rawEmail);
  if (!email) return { ok: false, error: "email_invalid", status: 400 };
  const db2 = env.LICENSE_DB;
  const der = await licenseKey(env);
  if (!db2 || !der) return { ok: false, error: "not_configured", status: 503 };
  let row = await readRow(db2, key);
  if (!row) return { ok: false, error: "key_unknown", status: 404 };
  if (row.revoked) return { ok: false, error: "key_revoked", status: 403 };
  if (!row.installation_id) {
    const days = Math.max(1, Number(row.days) || 30);
    await db2.prepare(
      "UPDATE license_keys SET installation_id = ?, activated_at = ?, exp = ?, email = ? WHERE key = ? AND installation_id IS NULL"
    ).bind(iid, now2, now2 + days * 86400, email, key).run();
    row = await readRow(db2, key);
    if (!row) return { ok: false, error: "key_unknown", status: 404 };
  }
  if (row.installation_id !== iid) return { ok: false, error: "key_used", status: 409 };
  if (!row.email) {
    await db2.prepare("UPDATE license_keys SET email = ? WHERE key = ? AND email IS NULL").bind(email, key).run();
    row.email = email;
  }
  const exp = Number(row.exp) || 0;
  if (exp && exp < now2) return { ok: false, error: "key_expired", status: 403 };
  const tier = TIER_FEATURES[row.tier] ? row.tier : "basic";
  const cap = row.max_accounts === null || row.max_accounts === void 0 ? TIER_ACCOUNT_CAP[tier] : Number(row.max_accounts);
  const customer = String(row.customer || row.email || key);
  const license = await signLicense(
    {
      v: 1,
      customer,
      tier,
      features: TIER_FEATURES[tier],
      max_ad_accounts: cap,
      exp,
      installation_id: iid,
      note: `key:${key}`
    },
    der
  );
  return { ok: true, license, tier, exp, customer };
}

// src/ratelimit.ts
var hits = /* @__PURE__ */ new Map();
function memoryAllow(bucket, key, limit, windowMs, now2 = Date.now()) {
  const id = `${bucket}\0${key.slice(0, 200)}`;
  const start2 = now2 - windowMs;
  const recent = (hits.get(id) || []).filter((stamp) => stamp > start2);
  if (recent.length >= limit) {
    hits.set(id, recent);
    return false;
  }
  recent.push(now2);
  hits.set(id, recent);
  return true;
}
async function allow(binding, bucket, key, limit, periodSec) {
  if (binding && typeof binding.limit === "function") {
    const result = await binding.limit({ key: key.slice(0, 200) });
    return !!result?.success;
  }
  return memoryAllow(bucket, key, limit, periodSec * 1e3);
}

// src/accounts.ts
var EMAIL_RE2 = /^[^\s@<>"',;]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$/;
var IID_RE2 = /^[0-9a-f]{32}$/;
var PBKDF2_ITER = 1e5;
var USER_SESSION_DAYS = 30;
var ADMIN_SESSION_HOURS = 12;
var LICENSE_WINDOW = 7 * 86400;
var TIERS = ["basic", "pro", "agency", "ai"];
var TIER_LABEL = { basic: "Basic", pro: "Pro", agency: "Agency", ai: "AI" };
var TIER_ACCOUNT_CAP2 = { basic: 5, pro: 0, agency: 0, ai: 0 };
var DEFAULT_CONTACT = "Li\xEAn h\u1EC7 ng\u01B0\u1EDDi b\xE1n qua Zalo 0775434989 \u0111\u1EC3 k\xEDch ho\u1EA1t g\xF3i.";
function contactOf(env) {
  return (env.SELLER_CONTACT || "").trim() || DEFAULT_CONTACT;
}
function now() {
  return Math.floor(Date.now() / 1e3);
}
function normalizeEmail2(raw) {
  const email = String(raw ?? "").trim().toLowerCase();
  return email.length <= 254 && EMAIL_RE2.test(email) ? email : "";
}
function clean(raw, max) {
  return String(raw ?? "").replace(/[\u0000-\u001f\u007f]/g, " ").trim().slice(0, max);
}
function randomToken(bytes = 32) {
  return b64uEncode(crypto.getRandomValues(new Uint8Array(bytes)));
}
async function pbkdf2(password, salt, iterations) {
  const key = await crypto.subtle.importKey("raw", source(utf8(password)), "PBKDF2", false, ["deriveBits"]);
  const bits = await crypto.subtle.deriveBits({ name: "PBKDF2", hash: "SHA-256", salt: source(salt), iterations }, key, 256);
  return new Uint8Array(bits);
}
async function hashPassword(password) {
  const salt = crypto.getRandomValues(new Uint8Array(16));
  const hash = await pbkdf2(password, salt, PBKDF2_ITER);
  return `pbkdf2-sha256$${PBKDF2_ITER}$${b64Encode(salt)}$${b64Encode(hash)}`;
}
function sameBytes(a, b) {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a[i] ^ b[i];
  return diff === 0;
}
async function verifyPassword(password, stored) {
  const parts = String(stored || "").split("$");
  if (parts.length !== 4 || parts[0] !== "pbkdf2-sha256") return false;
  const iterations = Number(parts[1]);
  if (!Number.isInteger(iterations) || iterations < 1e4 || iterations > PBKDF2_ITER) return false;
  try {
    const got = await pbkdf2(password, b64Decode(parts[2]), iterations);
    return sameBytes(got, b64Decode(parts[3]));
  } catch {
    return false;
  }
}
function passwordProblem(password, again, email) {
  if (password.length < 8) return "M\u1EADt kh\u1EA9u c\u1EA7n \xEDt nh\u1EA5t 8 k\xFD t\u1EF1.";
  if (password.length > 128) return "M\u1EADt kh\u1EA9u qu\xE1 d\xE0i.";
  if (again !== null && password !== again) return "Hai l\u1EA7n nh\u1EADp m\u1EADt kh\u1EA9u kh\xF4ng kh\u1EDBp.";
  const local = email.split("@")[0].toLowerCase();
  if (local.length >= 4 && password.toLowerCase().includes(local)) return "M\u1EADt kh\u1EA9u kh\xF4ng \u0111\u01B0\u1EE3c ch\u1EE9a ph\u1EA7n \u0111\u1EA7u email.";
  return "";
}
function db(env) {
  if (!env.LICENSE_DB) throw new Error("no_db");
  return env.LICENSE_DB;
}
async function accountByEmail(env, email) {
  return await db(env).prepare("SELECT * FROM accounts WHERE email = ?").bind(email).first();
}
async function accountById(env, id) {
  return await db(env).prepare("SELECT * FROM accounts WHERE id = ?").bind(id).first();
}
async function devicesOf(env, accountId) {
  const rows = await db(env).prepare("SELECT * FROM account_devices WHERE account_id = ? ORDER BY first_seen").bind(accountId).all();
  return rows.results || [];
}
function planState(acc, at = now()) {
  if (acc.disabled) return "disabled";
  if (!acc.tier || !TIER_FEATURES[acc.tier]) return "no_plan";
  if (acc.exp && acc.exp < at) return "expired";
  return "active";
}
var USER_COOKIE = "af_s";
var ADMIN_COOKIE = "af_a";
function readCookie(request, name) {
  const raw = request.headers.get("cookie") || "";
  for (const part of raw.split(";")) {
    const [k, ...v] = part.trim().split("=");
    if (k === name) return v.join("=");
  }
  return "";
}
function cookie(name, value, maxAge) {
  return `${name}=${value}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=${maxAge}`;
}
async function newSession(env, kind, accountId, seconds) {
  const token = randomToken();
  await db(env).prepare("INSERT INTO web_sessions (token_hash, kind, account_id, exp) VALUES (?, ?, ?, ?)").bind(await sha256Hex(token), kind, accountId, now() + seconds).run();
  await db(env).prepare("DELETE FROM web_sessions WHERE exp < ?").bind(now()).run();
  return token;
}
async function sessionAccount(env, request, kind) {
  const token = readCookie(request, kind === "user" ? USER_COOKIE : ADMIN_COOKIE);
  if (!token || token.length > 100) return null;
  const row = await db(env).prepare("SELECT account_id, exp FROM web_sessions WHERE token_hash = ? AND kind = ?").bind(await sha256Hex(token), kind).first();
  if (!row || row.exp < now()) return null;
  return Number(row.account_id);
}
async function endSession(env, request, kind) {
  const token = readCookie(request, kind === "user" ? USER_COOKIE : ADMIN_COOKIE);
  if (token) await db(env).prepare("DELETE FROM web_sessions WHERE token_hash = ?").bind(await sha256Hex(token)).run();
}
function esc(value) {
  return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}
var CSS = `*{box-sizing:border-box}body{margin:0;font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:#f3f4f6;color:#161823}
a{color:#e11d48}header{background:#fff;border-bottom:1px solid #e5e7eb;padding:14px 24px;display:flex;gap:16px;align-items:center}
.brand{font-weight:700;font-size:18px;text-decoration:none;color:#161823}.brand span{color:#fe2c55}header nav{margin-left:auto;display:flex;gap:14px;align-items:center}
main{max-width:1100px;margin:32px auto;padding:0 16px}.card{background:#fff;border:1px solid #e5e7eb;border-radius:12px;padding:24px;margin-bottom:16px}
.narrow{max-width:440px;margin-left:auto;margin-right:auto}h1{font-size:22px;margin:0 0 6px}h2{font-size:17px;margin:0 0 12px}p.sub{color:#6b7280;margin:0 0 18px}
label{display:block;font-weight:600;font-size:13px;margin:12px 0 4px}input,select,textarea{width:100%;padding:9px 11px;border:1px solid #d1d5db;border-radius:8px;font:inherit;background:#fff}
button,.btn{display:inline-block;border:0;border-radius:8px;padding:10px 16px;font:inherit;font-weight:600;cursor:pointer;background:#e11d48;color:#fff;text-decoration:none}
.btn2{background:#fff;color:#161823;border:1px solid #d1d5db}.small{padding:6px 10px;font-size:13px}.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.msg{padding:10px 12px;border-radius:8px;margin-bottom:14px}.err{background:#fef2f2;color:#b91c1c;border:1px solid #fecaca}.ok{background:#f0fdf4;color:#166534;border:1px solid #bbf7d0}
.muted{color:#6b7280;font-size:13px}table{width:100%;border-collapse:collapse;font-size:14px}th,td{text-align:left;padding:8px;border-bottom:1px solid #f1f1f1;vertical-align:top}
.badge{display:inline-block;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:600}.b-on{background:#dcfce7;color:#166534}.b-off{background:#fef3c7;color:#92400e}.b-err{background:#fee2e2;color:#b91c1c}
.hero{text-align:center;padding:40px 24px}.hero h1{font-size:32px}td .row input,td .row select{width:auto}`;
function page(title, body, nav = "") {
  const html = `<!doctype html><html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>${esc(title)} \xB7 AdFlow Pro</title><style>${CSS}</style></head><body>
<header><a class="brand" href="/">Ad<span>Flow</span> Pro</a><nav>${nav}</nav></header><main>${body}</main></body></html>`;
  return new Response(html, {
    headers: {
      "content-type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
      "Referrer-Policy": "same-origin",
      "X-Frame-Options": "DENY",
      "X-Content-Type-Options": "nosniff",
      "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
    }
  });
}
function redirect(location, setCookie) {
  const headers = new Headers({ Location: location, "Cache-Control": "no-store" });
  if (setCookie) headers.append("Set-Cookie", setCookie);
  return new Response(null, { status: 303, headers });
}
function msg(kind, text) {
  return text ? `<div class="msg ${kind}" role="${kind === "err" ? "alert" : "status"}">${esc(text)}</div>` : "";
}
function dateVN(ts) {
  if (!ts) return "Kh\xF4ng h\u1EBFt h\u1EA1n";
  const d = new Date((ts + 7 * 3600) * 1e3);
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getUTCDate())}/${p(d.getUTCMonth() + 1)}/${d.getUTCFullYear()}`;
}
function planBadge(acc) {
  const state = planState(acc);
  const name = esc(TIER_LABEL[acc.tier || ""] || acc.tier || "");
  if (state === "active") return `<span class="badge b-on">${name} \xB7 h\u1EA1n ${esc(dateVN(acc.exp))}</span>`;
  if (state === "expired") return `<span class="badge b-err">${name} \xB7 h\u1EBFt h\u1EA1n ${esc(dateVN(acc.exp))}</span>`;
  if (state === "disabled") return `<span class="badge b-err">\u0110\xE3 kho\xE1</span>`;
  return `<span class="badge b-off">Ch\u01B0a c\xF3 g\xF3i</span>`;
}
async function form(request) {
  const text = (await request.text()).slice(0, 2e4);
  return new URLSearchParams(text);
}
function sameOrigin(request) {
  const origin = request.headers.get("origin");
  const host = new URL(request.url).origin;
  if (origin) return origin === host;
  const referer = request.headers.get("referer");
  return !!referer && (referer === host || referer.startsWith(host + "/"));
}
function ip(request) {
  return (request.headers.get("cf-connecting-ip") || "unknown").slice(0, 100);
}
async function limited(env, bucket, key, limit = 10) {
  const binding = env.RATE_LIMIT_BACKEND === "memory" ? void 0 : env.RL_ACTIVATE;
  return !await allow(binding, bucket, `${bucket}:${key}`, limit, 60);
}
function userNav(signedIn) {
  return signedIn ? `<a href="/tai-khoan">T\xE0i kho\u1EA3n</a><form method="post" action="/dang-xuat" style="margin:0"><button class="btn2 small">\u0110\u0103ng xu\u1EA5t</button></form>` : `<a href="/dang-nhap">\u0110\u0103ng nh\u1EADp</a><a href="/dang-ky">\u0110\u0103ng k\xFD</a>`;
}
function home(env, signedIn) {
  const links = [
    env.DOWNLOAD_WINDOWS ? `<a class="btn" href="${esc(env.DOWNLOAD_WINDOWS)}">T\u1EA3i cho Windows</a>` : "",
    env.DOWNLOAD_MAC ? `<a class="btn btn2" href="${esc(env.DOWNLOAD_MAC)}">T\u1EA3i cho Mac</a>` : ""
  ].filter(Boolean).join(" ");
  const actions = signedIn ? `<a class="btn" href="/tai-khoan">V\xE0o t\xE0i kho\u1EA3n</a>` : `<a class="btn" href="/dang-ky">\u0110\u0103ng k\xFD t\xE0i kho\u1EA3n</a><a class="btn btn2" href="/dang-nhap">\u0110\u0103ng nh\u1EADp</a>`;
  return page(
    "Trang ch\u1EE7",
    `<div class="card hero"><h1>AdFlow Pro</h1><p class="sub">T\u1EA1o qu\u1EA3ng c\xE1o TikTok h\xE0ng lo\u1EA1t cho nhi\u1EC1u t\xE0i kho\u1EA3n qu\u1EA3ng c\xE1o, t\u1EEB m\u1ED9t m\u1EABu.</p>
<div class="row" style="justify-content:center">${actions}</div>${links ? `<div class="row" style="justify-content:center;margin-top:20px">${links}</div>` : ""}</div>
<div class="card"><h2>B\u1EAFt \u0111\u1EA7u th\u1EBF n\xE0o?</h2><ol><li>\u0110\u0103ng k\xFD t\xE0i kho\u1EA3n \u1EDF trang n\xE0y.</li><li>Li\xEAn h\u1EC7 ng\u01B0\u1EDDi b\xE1n qua Zalo <b>0775434989</b> \u0111\u1EC3 k\xEDch ho\u1EA1t g\xF3i cho t\xE0i kho\u1EA3n.</li>
<li>C\xE0i AdFlow Pro, m\u1EDF app, \u0111\u0103ng nh\u1EADp b\u1EB1ng email v\xE0 m\u1EADt kh\u1EA9u v\u1EEBa \u0111\u0103ng k\xFD.</li></ol></div>`,
    userNav(signedIn)
  );
}
function registerForm(error = "", values = {}) {
  return page(
    "\u0110\u0103ng k\xFD",
    `<div class="card narrow"><h1>\u0110\u0103ng k\xFD t\xE0i kho\u1EA3n</h1><p class="sub">D\xF9ng email n\xE0y \u0111\u1EC3 \u0111\u0103ng nh\u1EADp app AdFlow Pro.</p>${msg("err", error)}
<form method="post" action="/dang-ky">
<label for="email">Email</label><input id="email" name="email" type="email" autocomplete="email" required value="${esc(values.email)}">
<label for="name">H\u1ECD t\xEAn</label><input id="name" name="name" autocomplete="name" maxlength="100" value="${esc(values.name)}">
<label for="phone">S\u1ED1 \u0111i\u1EC7n tho\u1EA1i / Zalo</label><input id="phone" name="phone" autocomplete="tel" maxlength="30" value="${esc(values.phone)}">
<label for="password">M\u1EADt kh\u1EA9u (\xEDt nh\u1EA5t 8 k\xFD t\u1EF1)</label><input id="password" name="password" type="password" autocomplete="new-password" required minlength="8">
<label for="again">Nh\u1EADp l\u1EA1i m\u1EADt kh\u1EA9u</label><input id="again" name="again" type="password" autocomplete="new-password" required minlength="8">
<p style="margin-top:18px"><button>\u0110\u0103ng k\xFD</button></p></form>
<p class="muted">\u0110\xE3 c\xF3 t\xE0i kho\u1EA3n? <a href="/dang-nhap">\u0110\u0103ng nh\u1EADp</a></p></div>`,
    userNav(false)
  );
}
function loginForm(error = "", email = "") {
  return page(
    "\u0110\u0103ng nh\u1EADp",
    `<div class="card narrow"><h1>\u0110\u0103ng nh\u1EADp</h1>${msg("err", error)}
<form method="post" action="/dang-nhap">
<label for="email">Email</label><input id="email" name="email" type="email" autocomplete="email" required value="${esc(email)}">
<label for="password">M\u1EADt kh\u1EA9u</label><input id="password" name="password" type="password" autocomplete="current-password" required>
<p style="margin-top:18px"><button>\u0110\u0103ng nh\u1EADp</button></p></form>
<p class="muted">Ch\u01B0a c\xF3 t\xE0i kho\u1EA3n? <a href="/dang-ky">\u0110\u0103ng k\xFD</a>. Qu\xEAn m\u1EADt kh\u1EA9u? Li\xEAn h\u1EC7 ng\u01B0\u1EDDi b\xE1n \u0111\u1EC3 \u0111\u1EB7t l\u1EA1i.</p></div>`,
    userNav(false)
  );
}
async function register(request, env) {
  const data = await form(request);
  const values = { email: clean(data.get("email"), 254), name: clean(data.get("name"), 100), phone: clean(data.get("phone"), 30) };
  if (await limited(env, "register", ip(request), 5)) return registerForm("Th\u1EED l\u1EA1i sau 1 ph\xFAt.", values);
  const email = normalizeEmail2(values.email);
  if (!email) return registerForm("Email kh\xF4ng h\u1EE3p l\u1EC7.", values);
  const password = String(data.get("password") || "");
  const problem = passwordProblem(password, String(data.get("again") || ""), email);
  if (problem) return registerForm(problem, values);
  if (await accountByEmail(env, email)) return registerForm("Email n\xE0y \u0111\xE3 c\xF3 t\xE0i kho\u1EA3n. H\xE3y \u0111\u0103ng nh\u1EADp.", values);
  await db(env).prepare("INSERT INTO accounts (email, pass_hash, name, phone, max_devices, disabled, created_at) VALUES (?, ?, ?, ?, 1, 0, ?)").bind(email, await hashPassword(password), values.name || null, values.phone || null, now()).run();
  const acc = await accountByEmail(env, email);
  if (!acc) return registerForm("Ch\u01B0a t\u1EA1o \u0111\u01B0\u1EE3c t\xE0i kho\u1EA3n. Th\u1EED l\u1EA1i.", values);
  const token = await newSession(env, "user", acc.id, USER_SESSION_DAYS * 86400);
  return redirect("/tai-khoan?moi=1", cookie(USER_COOKIE, token, USER_SESSION_DAYS * 86400));
}
async function login(request, env) {
  const data = await form(request);
  const email = normalizeEmail2(data.get("email"));
  if (await limited(env, "weblogin", ip(request))) return loginForm("Th\u1EED l\u1EA1i sau 1 ph\xFAt.", email);
  const acc = email ? await accountByEmail(env, email) : null;
  if (!acc || !await verifyPassword(String(data.get("password") || ""), acc.pass_hash)) {
    return loginForm("Email ho\u1EB7c m\u1EADt kh\u1EA9u kh\xF4ng \u0111\xFAng.", email);
  }
  const token = await newSession(env, "user", acc.id, USER_SESSION_DAYS * 86400);
  return redirect("/tai-khoan", cookie(USER_COOKIE, token, USER_SESSION_DAYS * 86400));
}
async function accountPage(request, env, notice = "", error = "") {
  const id = await sessionAccount(env, request, "user");
  if (!id) return redirect("/dang-nhap");
  const acc = await accountById(env, id);
  if (!acc) return redirect("/dang-nhap");
  if (new URL(request.url).searchParams.get("moi")) notice = notice || "\u0110\xE3 t\u1EA1o t\xE0i kho\u1EA3n.";
  const devices = await devicesOf(env, acc.id);
  const state = planState(acc);
  const contact = esc(contactOf(env));
  const planHelp = state === "active" ? `M\u1EDF app AdFlow Pro v\xE0 \u0111\u0103ng nh\u1EADp b\u1EB1ng <b>${esc(acc.email)}</b>.` : state === "no_plan" ? `T\xE0i kho\u1EA3n ch\u01B0a c\xF3 g\xF3i. ${contact}` : state === "expired" ? `G\xF3i \u0111\xE3 h\u1EBFt h\u1EA1n. ${contact}` : `T\xE0i kho\u1EA3n \u0111ang b\u1ECB kho\xE1. ${contact}`;
  const rows = devices.length ? devices.map(
    (d) => `<tr><td>${esc(d.label || "M\xE1y t\xEDnh")}<div class="muted">M\xE3 m\xE1y ${esc(d.installation_id.slice(0, 8))}</div></td>
<td>${esc(dateVN(d.first_seen))}</td><td>${esc(dateVN(d.last_seen))}</td>
<td><form method="post" action="/tai-khoan/go-may"><input type="hidden" name="iid" value="${esc(d.installation_id)}">
<button class="btn2 small">G\u1EE1 m\xE1y n\xE0y</button></form></td></tr>`
  ).join("") : `<tr><td colspan="4" class="muted">Ch\u01B0a c\xF3 m\xE1y n\xE0o \u0111\u0103ng nh\u1EADp.</td></tr>`;
  return page(
    "T\xE0i kho\u1EA3n",
    `${msg("ok", notice)}${msg("err", error)}
<div class="card"><h1>${esc(acc.name || acc.email)}</h1><p class="sub">${esc(acc.email)}</p>
<p>G\xF3i: ${planBadge(acc)}</p><p>${planHelp}</p></div>
<div class="card"><h2>M\xE1y \u0111ang d\xF9ng (${devices.length}/${acc.max_devices})</h2>
<p class="muted">\u0110\u1ED5i m\xE1y t\xEDnh: g\u1EE1 m\xE1y c\u0169 \u1EDF \u0111\xE2y r\u1ED3i \u0111\u0103ng nh\u1EADp app tr\xEAn m\xE1y m\u1EDBi. M\xE1y \u0111\xE3 g\u1EE1 s\u1EBD d\u1EEBng trong v\xE0i ng\xE0y.</p>
<table><thead><tr><th>M\xE1y</th><th>L\u1EA7n \u0111\u1EA7u</th><th>G\u1EA7n nh\u1EA5t</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>
<div class="card narrow" style="margin-left:0"><h2>\u0110\u1ED5i m\u1EADt kh\u1EA9u</h2>
<form method="post" action="/tai-khoan/doi-mat-khau"><label for="old">M\u1EADt kh\u1EA9u hi\u1EC7n t\u1EA1i</label><input id="old" name="old" type="password" autocomplete="current-password" required>
<label for="password">M\u1EADt kh\u1EA9u m\u1EDBi</label><input id="password" name="password" type="password" autocomplete="new-password" required minlength="8">
<label for="again">Nh\u1EADp l\u1EA1i m\u1EADt kh\u1EA9u m\u1EDBi</label><input id="again" name="again" type="password" autocomplete="new-password" required minlength="8">
<p style="margin-top:14px"><button>\u0110\u1ED5i m\u1EADt kh\u1EA9u</button></p></form></div>`,
    userNav(true)
  );
}
async function removeDevice(request, env) {
  const id = await sessionAccount(env, request, "user");
  if (!id) return redirect("/dang-nhap");
  const iid = String((await form(request)).get("iid") || "");
  await db(env).prepare("DELETE FROM account_devices WHERE account_id = ? AND installation_id = ?").bind(id, iid).run();
  return accountPage(request, env, "\u0110\xE3 g\u1EE1 m\xE1y. C\xF3 th\u1EC3 \u0111\u0103ng nh\u1EADp app tr\xEAn m\xE1y kh\xE1c.");
}
async function changePassword(request, env) {
  const id = await sessionAccount(env, request, "user");
  if (!id) return redirect("/dang-nhap");
  const acc = await accountById(env, id);
  if (!acc) return redirect("/dang-nhap");
  const data = await form(request);
  if (!await verifyPassword(String(data.get("old") || ""), acc.pass_hash)) return accountPage(request, env, "", "M\u1EADt kh\u1EA9u hi\u1EC7n t\u1EA1i kh\xF4ng \u0111\xFAng.");
  const password = String(data.get("password") || "");
  const problem = passwordProblem(password, String(data.get("again") || ""), acc.email);
  if (problem) return accountPage(request, env, "", problem);
  await db(env).prepare("UPDATE accounts SET pass_hash = ? WHERE id = ?").bind(await hashPassword(password), id).run();
  return accountPage(request, env, "\u0110\xE3 \u0111\u1ED5i m\u1EADt kh\u1EA9u.");
}
function adminLoginForm(error = "") {
  return page(
    "Qu\u1EA3n tr\u1ECB",
    `<div class="card narrow"><h1>Qu\u1EA3n tr\u1ECB AdFlow</h1>${msg("err", error)}
<form method="post" action="/admin/dang-nhap"><label for="email">Email qu\u1EA3n tr\u1ECB</label><input id="email" name="email" type="email" required>
<label for="password">M\u1EADt kh\u1EA9u</label><input id="password" name="password" type="password" required autocomplete="current-password">
<p style="margin-top:18px"><button>\u0110\u0103ng nh\u1EADp</button></p></form></div>`
  );
}
async function adminLogin(request, env) {
  const data = await form(request);
  const email = normalizeEmail2(data.get("email"));
  if (await limited(env, "adminlogin", ip(request), 5)) return adminLoginForm("Th\u1EED l\u1EA1i sau 1 ph\xFAt.");
  const row = email ? await db(env).prepare("SELECT id, pass_hash FROM admins WHERE email = ?").bind(email).first() : null;
  if (!row || !await verifyPassword(String(data.get("password") || ""), row.pass_hash)) return adminLoginForm("Sai email ho\u1EB7c m\u1EADt kh\u1EA9u qu\u1EA3n tr\u1ECB.");
  const token = await newSession(env, "admin", row.id, ADMIN_SESSION_HOURS * 3600);
  return redirect("/admin", cookie(ADMIN_COOKIE, token, ADMIN_SESSION_HOURS * 3600));
}
var ADMIN_NAV = `<a href="/admin">Kh\xE1ch h\xE0ng</a><a href="/admin/bao-loi">B\xE1o l\u1ED7i</a><a href="/admin/ban-moi">B\u1EA3n m\u1EDBi</a><form method="post" action="/admin/dang-xuat" style="margin:0"><button class="btn2 small">Tho\xE1t</button></form>`;
async function adminHome(request, env, notice = "", error = "") {
  if (!await sessionAccount(env, request, "admin")) return adminLoginForm();
  const q = clean(new URL(request.url).searchParams.get("q"), 100).toLowerCase();
  const like = `%${q}%`;
  const rows = (await db(env).prepare(
    "SELECT a.*, (SELECT COUNT(*) FROM account_devices d WHERE d.account_id = a.id) AS devices FROM accounts a WHERE (? = '' OR lower(a.email) LIKE ? OR lower(coalesce(a.name,'')) LIKE ? OR coalesce(a.phone,'') LIKE ?) ORDER BY a.created_at DESC LIMIT 300"
  ).bind(q, like, like, like).all()).results || [];
  const tierOptions = (cur) => `<option value="">Ch\u01B0a c\xF3 g\xF3i</option>` + TIERS.map((t) => `<option value="${t}"${cur === t ? " selected" : ""}>${TIER_LABEL[t]}</option>`).join("");
  const body = rows.map(
    (a) => `<tr><td><b>${esc(a.email)}</b><div class="muted">${esc(a.name || "")} ${esc(a.phone || "")}</div><div class="muted">\u0110\u0103ng k\xFD ${esc(dateVN(a.created_at))}${a.note ? " \xB7 " + esc(a.note) : ""}</div></td>
<td>${planBadge(a)}<div class="muted">M\xE1y: ${a.devices}/${a.max_devices}</div></td>
<td><form method="post" action="/admin/tai-khoan" class="row"><input type="hidden" name="id" value="${a.id}">
<select name="tier" aria-label="G\xF3i">${tierOptions(a.tier)}</select>
<select name="days" aria-label="Th\u1EDDi h\u1EA1n"><option value="">Gi\u1EEF h\u1EA1n</option><option value="30">+30 ng\xE0y</option><option value="90">+90 ng\xE0y</option><option value="180">+180 ng\xE0y</option><option value="365">+365 ng\xE0y</option><option value="0">Kh\xF4ng h\u1EBFt h\u1EA1n</option></select>
<input name="max_devices" type="number" min="1" max="50" value="${a.max_devices}" style="width:64px" title="S\u1ED1 m\xE1y t\u1ED1i \u0111a" aria-label="S\u1ED1 m\xE1y t\u1ED1i \u0111a">
<input name="note" value="${esc(a.note || "")}" placeholder="Ghi ch\xFA" style="width:130px" aria-label="Ghi ch\xFA">
<button class="small" name="action" value="save">L\u01B0u</button>
<button class="btn2 small" name="action" value="reset_devices">G\u1EE1 h\u1EBFt m\xE1y</button>
<button class="btn2 small" name="action" value="${a.disabled ? "enable" : "disable"}">${a.disabled ? "M\u1EDF kho\xE1" : "Kho\xE1"}</button>
<button class="btn2 small" name="action" value="reset_password">\u0110\u1EB7t l\u1EA1i m\u1EADt kh\u1EA9u</button></form></td></tr>`
  ).join("");
  return page(
    "Kh\xE1ch h\xE0ng",
    `${msg("ok", notice)}${msg("err", error)}<div class="card"><div class="row"><h1 style="margin-right:auto">Kh\xE1ch h\xE0ng (${rows.length})</h1>
<form method="get" action="/admin" class="row"><input name="q" value="${esc(q)}" placeholder="T\xECm email, t\xEAn, S\u0110T" style="width:240px"><button class="btn2 small">T\xECm</button></form></div>
<p class="muted">C\u1EA5p g\xF3i: ch\u1ECDn g\xF3i + s\u1ED1 ng\xE0y r\u1ED3i b\u1EA5m L\u01B0u. \xAB+30 ng\xE0y\xBB c\u1ED9ng th\xEAm t\u1EEB h\u1EA1n hi\u1EC7n t\u1EA1i (ho\u1EB7c t\u1EEB h\xF4m nay n\u1EBFu \u0111\xE3 h\u1EBFt h\u1EA1n/ch\u01B0a c\xF3 g\xF3i). App c\u1EE7a kh\xE1ch t\u1EF1 nh\u1EADn g\xF3i m\u1EDBi trong v\xF2ng 1 ng\xE0y, ho\u1EB7c ngay khi kh\xE1ch \u0111\u0103ng nh\u1EADp l\u1EA1i.</p>
<table><thead><tr><th>Kh\xE1ch</th><th>G\xF3i</th><th>Thao t\xE1c</th></tr></thead><tbody>${body || `<tr><td colspan="3" class="muted">Ch\u01B0a c\xF3 kh\xE1ch n\xE0o.</td></tr>`}</tbody></table></div>`,
    ADMIN_NAV
  );
}
async function adminUpdate(request, env) {
  if (!await sessionAccount(env, request, "admin")) return adminLoginForm();
  const data = await form(request);
  const id = Number(data.get("id"));
  const acc = Number.isInteger(id) ? await accountById(env, id) : null;
  if (!acc) return adminHome(request, env, "", "Kh\xF4ng th\u1EA5y t\xE0i kho\u1EA3n.");
  const action = String(data.get("action") || "save");
  const d = db(env);
  if (action === "reset_devices") {
    await d.prepare("DELETE FROM account_devices WHERE account_id = ?").bind(id).run();
    return adminHome(request, env, `\u0110\xE3 g\u1EE1 h\u1EBFt m\xE1y c\u1EE7a ${acc.email}.`);
  }
  if (action === "disable" || action === "enable") {
    await d.prepare("UPDATE accounts SET disabled = ? WHERE id = ?").bind(action === "disable" ? 1 : 0, id).run();
    return adminHome(request, env, `${action === "disable" ? "\u0110\xE3 kho\xE1" : "\u0110\xE3 m\u1EDF kho\xE1"} ${acc.email}.`);
  }
  if (action === "reset_password") {
    const temp = randomToken(9).replace(/[-_]/g, "x");
    await d.prepare("UPDATE accounts SET pass_hash = ? WHERE id = ?").bind(await hashPassword(temp), id).run();
    return adminHome(request, env, `M\u1EADt kh\u1EA9u m\u1EDBi c\u1EE7a ${acc.email}: ${temp} \u2014 g\u1EEDi cho kh\xE1ch v\xE0 nh\u1EAFc kh\xE1ch \u0111\u1ED5i l\u1EA1i trong trang T\xE0i kho\u1EA3n.`);
  }
  const tier = String(data.get("tier") || "");
  const daysRaw = String(data.get("days") || "");
  const maxDevices = Math.min(50, Math.max(1, Number(data.get("max_devices")) || acc.max_devices || 1));
  const note = clean(data.get("note"), 200);
  const newTier = tier && TIER_FEATURES[tier] ? tier : null;
  if (newTier && !daysRaw && !acc.tier) return adminHome(request, env, "", "C\u1EA5p g\xF3i l\u1EA7n \u0111\u1EA7u c\u1EA7n ch\u1ECDn s\u1ED1 ng\xE0y.");
  const t = now();
  let exp = acc.exp;
  if (daysRaw === "0") exp = 0;
  else if (daysRaw) {
    const days = Math.min(3650, Math.max(1, Number(daysRaw) || 0));
    const base = acc.tier && acc.exp && acc.exp > t ? acc.exp : t;
    exp = base + days * 86400;
  }
  await d.prepare("UPDATE accounts SET tier = ?, exp = ?, max_devices = ?, note = ? WHERE id = ?").bind(newTier, newTier ? exp : null, maxDevices, note || null, id).run();
  return adminHome(request, env, `\u0110\xE3 l\u01B0u ${acc.email}.`);
}
function apiJson(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "content-type": "application/json; charset=utf-8", "Cache-Control": "no-store", "Referrer-Policy": "no-referrer" }
  });
}
var readyFor2 = "";
async function licenseDer(env) {
  const raw = (env.LICENSE_SIGNING_KEY || "").trim();
  if (!raw) return null;
  try {
    const der = raw.includes("BEGIN") ? pemToDer(raw) : b64Decode(raw);
    if (readyFor2 !== raw) {
      await crypto.subtle.importKey("pkcs8", source(der), { name: "Ed25519" }, false, ["sign"]);
      readyFor2 = raw;
    }
    return der;
  } catch {
    return null;
  }
}
async function issue(env, acc, iid) {
  const der = await licenseDer(env);
  if (!der || !acc.tier) return null;
  const until = now() + LICENSE_WINDOW;
  const exp = acc.exp ? Math.min(acc.exp, until) : until;
  const license = await signLicense(
    {
      v: 1,
      customer: acc.name || acc.email,
      tier: acc.tier,
      features: TIER_FEATURES[acc.tier],
      max_ad_accounts: TIER_ACCOUNT_CAP2[acc.tier] ?? 0,
      exp,
      installation_id: iid,
      note: `acct:${acc.id}`
    },
    der
  );
  return { license, exp };
}
function planError(state) {
  return state === "no_plan" ? "no_plan" : state === "expired" ? "expired" : "disabled";
}
async function readBody(request) {
  const raw = (await request.text()).slice(0, 2e4);
  try {
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : null;
  } catch {
    return null;
  }
}
async function appLogin(request, env) {
  const body = await readBody(request);
  if (!body) return apiJson({ ok: false, error: "bad_request" }, 400);
  const iid = String(body.installation_id || "");
  if (!IID_RE2.test(iid)) return apiJson({ ok: false, error: "bad_request" }, 400);
  if (await limited(env, "applogin", ip(request))) return apiJson({ ok: false, error: "rate_limited" }, 429);
  const email = normalizeEmail2(body.email);
  const acc = email ? await accountByEmail(env, email) : null;
  if (!acc || !await verifyPassword(String(body.password || ""), acc.pass_hash)) return apiJson({ ok: false, error: "bad_credentials" }, 401);
  const state = planState(acc);
  if (state !== "active") return apiJson({ ok: false, error: planError(state), contact: contactOf(env) }, 403);
  const devices = await devicesOf(env, acc.id);
  const known = devices.find((d) => d.installation_id === iid);
  if (!known && devices.length >= Math.max(1, acc.max_devices)) {
    return apiJson({ ok: false, error: "device_limit", max_devices: acc.max_devices }, 409);
  }
  const refresh = randomToken();
  const label = clean(body.device_label, 80) || null;
  const t = now();
  if (known) {
    await db(env).prepare("UPDATE account_devices SET refresh_hash = ?, last_seen = ?, label = coalesce(?, label) WHERE account_id = ? AND installation_id = ?").bind(await sha256Hex(refresh), t, label, acc.id, iid).run();
  } else {
    await db(env).prepare("INSERT INTO account_devices (account_id, installation_id, label, refresh_hash, first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?)").bind(acc.id, iid, label, await sha256Hex(refresh), t, t).run();
  }
  const issued = await issue(env, acc, iid);
  if (!issued) return apiJson({ ok: false, error: "not_configured" }, 503);
  return apiJson({ ok: true, license: issued.license, exp: issued.exp, tier: acc.tier, plan_exp: acc.exp || 0, email: acc.email, refresh });
}
async function appRefresh(request, env) {
  const body = await readBody(request);
  if (!body) return apiJson({ ok: false, error: "bad_request" }, 400);
  const iid = String(body.installation_id || "");
  const refresh = String(body.refresh || "");
  if (!IID_RE2.test(iid) || refresh.length < 20 || refresh.length > 100) return apiJson({ ok: false, error: "bad_request" }, 400);
  if (await limited(env, "apprefresh", iid, 20)) return apiJson({ ok: false, error: "rate_limited" }, 429);
  const device = await db(env).prepare("SELECT * FROM account_devices WHERE installation_id = ? AND refresh_hash = ?").bind(iid, await sha256Hex(refresh)).first();
  if (!device) return apiJson({ ok: false, error: "device_removed" }, 401);
  const acc = await accountById(env, device.account_id);
  if (!acc) return apiJson({ ok: false, error: "device_removed" }, 401);
  const state = planState(acc);
  if (state !== "active") return apiJson({ ok: false, error: planError(state), contact: contactOf(env) }, 403);
  await db(env).prepare("UPDATE account_devices SET last_seen = ? WHERE account_id = ? AND installation_id = ?").bind(now(), acc.id, iid).run();
  const issued = await issue(env, acc, iid);
  if (!issued) return apiJson({ ok: false, error: "not_configured" }, 503);
  return apiJson({ ok: true, license: issued.license, exp: issued.exp, tier: acc.tier, plan_exp: acc.exp || 0, email: acc.email });
}
var REPORT_MAX = 2e5;
var VERSION_RE = /^[0-9A-Za-z.+_-]{1,40}$/;
async function appReport(request, env) {
  if (await limited(env, "appreport", ip(request), 3)) return apiJson({ ok: false, error: "rate_limited" }, 429);
  let body = null;
  try {
    const parsed = JSON.parse((await request.text()).slice(0, REPORT_MAX + 4e3));
    body = parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : null;
  } catch {
    body = null;
  }
  if (!body) return apiJson({ ok: false, error: "bad_request" }, 400);
  const iid = String(body.installation_id || "");
  if (!IID_RE2.test(iid)) return apiJson({ ok: false, error: "bad_request" }, 400);
  const version = VERSION_RE.test(String(body.version || "")) ? String(body.version) : "";
  const email = normalizeEmail2(body.email) || "";
  const note = clean(body.note, 1e3);
  const log = String(body.log ?? "").slice(-REPORT_MAX);
  const res = await db(env).prepare("INSERT INTO app_reports (created_at, installation_id, email, version, note, body) VALUES (?, ?, ?, ?, ?, ?)").bind(now(), iid, email, version, note, log).run();
  const id = res.meta?.last_row_id ?? 0;
  await db(env).prepare("DELETE FROM app_reports WHERE id NOT IN (SELECT id FROM app_reports ORDER BY id DESC LIMIT ?)").bind(500).run();
  return apiJson({ ok: true, id });
}
async function getSetting(env, key) {
  const row = await db(env).prepare("SELECT value FROM app_settings WHERE key = ?").bind(key).first();
  return row?.value || "";
}
async function appLatest(env) {
  const [version, url, notes] = await Promise.all([
    getSetting(env, "latest_version"),
    getSetting(env, "latest_url"),
    getSetting(env, "latest_notes")
  ]);
  return apiJson({ ok: true, version, url, notes });
}
async function adminReports(request, env) {
  if (!await sessionAccount(env, request, "admin")) return adminLoginForm();
  const id = Number(new URL(request.url).searchParams.get("id"));
  if (Number.isInteger(id) && id > 0) {
    const r = await db(env).prepare("SELECT * FROM app_reports WHERE id = ?").bind(id).first();
    if (!r) return page("B\xE1o l\u1ED7i", msg("err", "Kh\xF4ng th\u1EA5y b\xE1o l\u1ED7i n\xE0y."), ADMIN_NAV);
    return page(
      `B\xE1o l\u1ED7i #${r.id}`,
      `<div class="card"><p><a href="/admin/bao-loi">\u2190 Danh s\xE1ch b\xE1o l\u1ED7i</a></p><h1>B\xE1o l\u1ED7i #${r.id}</h1>
<p class="muted">${esc(dateTimeVN(r.created_at))} \xB7 ${esc(r.email || "ch\u01B0a \u0111\u0103ng nh\u1EADp")} \xB7 b\u1EA3n ${esc(r.version || "?")} \xB7 m\xE1y ${esc(r.installation_id.slice(0, 12))}</p>
${r.note ? `<p><b>Kh\xE1ch ghi:</b> ${esc(r.note)}</p>` : ""}
<pre style="white-space:pre-wrap;font-size:12px;max-height:70vh;overflow:auto;background:#f6f6f6;padding:10px;border-radius:8px">${esc(r.body)}</pre></div>`,
      ADMIN_NAV
    );
  }
  const rows = (await db(env).prepare("SELECT id, created_at, installation_id, email, version, note FROM app_reports ORDER BY id DESC LIMIT ?").bind(200).all()).results || [];
  const body = rows.map(
    (r) => `<tr><td><a href="/admin/bao-loi?id=${r.id}">#${r.id}</a></td><td>${esc(dateTimeVN(r.created_at))}</td><td>${esc(r.email || "\u2014")}<div class="muted">m\xE1y ${esc(
      r.installation_id.slice(0, 12)
    )}</div></td><td>${esc(r.version || "")}</td><td>${esc(r.note || "")}</td></tr>`
  ).join("");
  return page(
    "B\xE1o l\u1ED7i",
    `<div class="card"><h1>B\xE1o l\u1ED7i t\u1EEB app (${rows.length})</h1><p class="muted">Kh\xE1ch b\u1EA5m \xABG\u1EEDi b\xE1o l\u1ED7i\xBB trong app (C\xE0i \u0111\u1EB7t ho\u1EB7c Tr\u1EE3 gi\xFAp). Nh\u1EADt k\xFD \u0111\xE3 \u0111\u01B0\u1EE3c xo\xE1 token tr\u01B0\u1EDBc khi g\u1EEDi.</p>
<table><thead><tr><th>#</th><th>L\xFAc</th><th>Kh\xE1ch</th><th>B\u1EA3n</th><th>Ghi ch\xFA</th></tr></thead><tbody>${body || `<tr><td colspan="5" class="muted">Ch\u01B0a c\xF3 b\xE1o l\u1ED7i n\xE0o.</td></tr>`}</tbody></table></div>`,
    ADMIN_NAV
  );
}
async function adminRelease(request, env) {
  if (!await sessionAccount(env, request, "admin")) return adminLoginForm();
  let notice = "";
  let error = "";
  if (request.method === "POST") {
    const data = await form(request);
    const version2 = clean(data.get("version"), 40);
    const url2 = clean(data.get("url"), 500);
    const notes2 = clean(data.get("notes"), 500);
    if (version2 && !VERSION_RE.test(version2)) error = "Phi\xEAn b\u1EA3n ch\u1EC9 g\u1ED3m ch\u1EEF, s\u1ED1 v\xE0 . + - _ (vd 1.0.0-rc+9e22b6b).";
    else if (url2 && !/^https:\/\/[^\s"'<>]+$/.test(url2)) error = "Link t\u1EA3i ph\u1EA3i b\u1EAFt \u0111\u1EA7u b\u1EB1ng https://";
    else {
      for (const [k, v] of [
        ["latest_version", version2],
        ["latest_url", url2],
        ["latest_notes", notes2]
      ]) {
        await db(env).prepare("INSERT INTO app_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value").bind(k, v).run();
      }
      notice = version2 ? `\u0110\xE3 b\xE1o b\u1EA3n ${version2} cho m\u1ECDi app.` : "\u0110\xE3 t\u1EAFt th\xF4ng b\xE1o b\u1EA3n m\u1EDBi.";
    }
  }
  const [version, url, notes] = await Promise.all([getSetting(env, "latest_version"), getSetting(env, "latest_url"), getSetting(env, "latest_notes")]);
  return page(
    "B\u1EA3n m\u1EDBi",
    `${msg("ok", notice)}${msg("err", error)}<div class="card"><h1>Th\xF4ng b\xE1o b\u1EA3n m\u1EDBi cho app</h1>
<p class="muted">App c\u1EE7a kh\xE1ch ki\u1EC3m tra m\u1ED7i ng\xE0y. B\u1EA3n \u0111ang c\xE0i c\u0169 h\u01A1n s\u1ED1 b\u1EA1n nh\u1EADp th\xEC app hi\u1EC7n d\u1EA3i \xABC\xF3 b\u1EA3n m\u1EDBi\xBB k\xE8m n\xFAt t\u1EA3i. \u0110\u1EC3 tr\u1ED1ng phi\xEAn b\u1EA3n \u0111\u1EC3 t\u1EAFt th\xF4ng b\xE1o.</p>
<form method="post" action="/admin/ban-moi">
<label>Phi\xEAn b\u1EA3n m\u1EDBi nh\u1EA5t<input name="version" value="${esc(version)}" placeholder="1.0.0-rc+9e22b6b"></label>
<label>Link t\u1EA3i b\u1ED9 c\xE0i (https, vd Google Drive)<input name="url" value="${esc(url)}" placeholder="https://..."></label>
<label>Ghi ch\xFA ng\u1EAFn cho kh\xE1ch<input name="notes" value="${esc(notes)}" placeholder="S\u1EEDa l\u1ED7i up \u1EA3nh, m\u1EDF app nhanh h\u01A1n"></label>
<button>L\u01B0u</button></form></div>`,
    ADMIN_NAV
  );
}
function dateTimeVN(ts) {
  const d = new Date((ts + 7 * 3600) * 1e3);
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getUTCHours())}:${p(d.getUTCMinutes())} ${p(d.getUTCDate())}/${p(d.getUTCMonth() + 1)}/${d.getUTCFullYear()}`;
}
var WEB = /* @__PURE__ */ new Set([
  "/",
  "/dang-ky",
  "/dang-nhap",
  "/dang-xuat",
  "/tai-khoan",
  "/tai-khoan/go-may",
  "/tai-khoan/doi-mat-khau",
  "/admin",
  "/admin/dang-nhap",
  "/admin/dang-xuat",
  "/admin/tai-khoan",
  "/admin/bao-loi",
  "/admin/ban-moi"
]);
var API = /* @__PURE__ */ new Set(["/account/app-login", "/account/app-refresh", "/app/report", "/app/latest"]);
async function handleAccounts(request, env, path) {
  if (!WEB.has(path) && !API.has(path)) return null;
  const isPost = request.method === "POST";
  if (!env.LICENSE_DB) return apiJson({ ok: false, error: "not_configured" }, 503);
  if (API.has(path)) {
    if (path === "/app/latest") return request.method === "GET" ? appLatest(env) : apiJson({ ok: false, error: "method_not_allowed" }, 405);
    if (!isPost) return apiJson({ ok: false, error: "method_not_allowed" }, 405);
    if (path === "/app/report") return appReport(request, env);
    return path === "/account/app-login" ? appLogin(request, env) : appRefresh(request, env);
  }
  if (!isPost && request.method !== "GET") return apiJson({ ok: false, error: "method_not_allowed" }, 405);
  if (isPost && !sameOrigin(request)) return page("L\u1ED7i", msg("err", "Y\xEAu c\u1EA7u kh\xF4ng h\u1EE3p l\u1EC7. M\u1EDF l\u1EA1i trang r\u1ED3i th\u1EED l\u1EA1i."));
  switch (path) {
    case "/":
      return home(env, !!await sessionAccount(env, request, "user"));
    case "/dang-ky":
      if (isPost) return register(request, env);
      return await sessionAccount(env, request, "user") ? redirect("/tai-khoan") : registerForm();
    case "/dang-nhap":
      if (isPost) return login(request, env);
      return await sessionAccount(env, request, "user") ? redirect("/tai-khoan") : loginForm();
    case "/dang-xuat":
      if (!isPost) return redirect("/");
      await endSession(env, request, "user");
      return redirect("/", cookie(USER_COOKIE, "", 0));
    case "/tai-khoan":
      return accountPage(request, env);
    case "/tai-khoan/go-may":
      return isPost ? removeDevice(request, env) : redirect("/tai-khoan");
    case "/tai-khoan/doi-mat-khau":
      return isPost ? changePassword(request, env) : redirect("/tai-khoan");
    case "/admin":
      return adminHome(request, env);
    case "/admin/dang-nhap":
      return isPost ? adminLogin(request, env) : redirect("/admin");
    case "/admin/dang-xuat":
      if (isPost) await endSession(env, request, "admin");
      return redirect("/admin", cookie(ADMIN_COOKIE, "", 0));
    case "/admin/tai-khoan":
      return isPost ? adminUpdate(request, env) : redirect("/admin");
    case "/admin/bao-loi":
      return isPost ? redirect("/admin/bao-loi") : adminReports(request, env);
    case "/admin/ban-moi":
      return adminRelease(request, env);
  }
  return null;
}

// src/env.ts
var VERSION = "1";

// src/seal.ts
var SEAL_SALT = utf8("adflow-broker-v1");
function aadBytes(nonce, iid) {
  return utf8(`${nonce}|${iid}`);
}
async function importPublic(raw) {
  return crypto.subtle.importKey("raw", source(raw), { name: "ECDH", namedCurve: "P-256" }, true, []);
}
async function importPrivate(pkcs8) {
  return crypto.subtle.importKey("pkcs8", source(pkcs8), { name: "ECDH", namedCurve: "P-256" }, true, ["deriveBits"]);
}
async function sharedSecret(privateKey, publicRaw) {
  const bits = await crypto.subtle.deriveBits({ name: "ECDH", public: await importPublic(publicRaw) }, privateKey, 256);
  return new Uint8Array(bits);
}
async function aesKey(shared, info, usage) {
  const hkdf = await crypto.subtle.importKey("raw", source(shared), "HKDF", false, ["deriveBits"]);
  const bits = await crypto.subtle.deriveBits(
    { name: "HKDF", hash: "SHA-256", salt: source(SEAL_SALT), info: source(info) },
    hkdf,
    256
  );
  return crypto.subtle.importKey("raw", bits, "AES-GCM", false, [usage]);
}
async function seal(payload, exePub, signingKey2, options = {}) {
  if (exePub.length !== 65 || exePub[0] !== 4) throw new Error("exe_pub");
  const ephemeral = options.ephemeralPkcs8 ? await importPrivate(options.ephemeralPkcs8) : (await crypto.subtle.generateKey({ name: "ECDH", namedCurve: "P-256" }, true, ["deriveBits"])).privateKey;
  const iv = options.iv ?? crypto.getRandomValues(new Uint8Array(12));
  if (iv.length !== 12) throw new Error("iv");
  const info = aadBytes(payload.nonce, payload.iid);
  const secret = await sharedSecret(ephemeral, exePub);
  const key = await aesKey(secret, info, "encrypt");
  const ciphertext = new Uint8Array(
    await crypto.subtle.encrypt({ name: "AES-GCM", iv: source(iv), additionalData: source(info), tagLength: 128 }, key, source(utf8(canonical(payload))))
  );
  const epk = new Uint8Array(await crypto.subtle.exportKey("raw", await publicFromPrivate(ephemeral)));
  const blob = { ct: b64uEncode(ciphertext), epk: b64uEncode(epk), iv: b64uEncode(iv), v: 1 };
  const r = b64uEncode(utf8(canonical(blob)));
  const sig = new Uint8Array(await crypto.subtle.sign("Ed25519", signingKey2, source(utf8(`${r}.${payload.nonce}`))));
  return { r, sig: b64uEncode(sig), n: payload.nonce };
}
async function publicFromPrivate(privateKey) {
  const jwk = await crypto.subtle.exportKey("jwk", privateKey);
  delete jwk.d;
  jwk.key_ops = [];
  return crypto.subtle.importKey("jwk", jwk, { name: "ECDH", namedCurve: "P-256" }, true, []);
}

// src/state.ts
async function hmacKey(secret) {
  return crypto.subtle.importKey("raw", source(utf8(secret)), { name: "HMAC", hash: "SHA-256" }, false, ["sign", "verify"]);
}
async function issueState(payload, secret) {
  const body = b64uEncode(utf8(canonical(payload)));
  const mac = new Uint8Array(await crypto.subtle.sign("HMAC", await hmacKey(secret), source(utf8(body))));
  return `${body}.${b64uEncode(mac)}`;
}
async function readState(token, secret, now2 = Math.floor(Date.now() / 1e3)) {
  const dot = token.indexOf(".");
  if (dot <= 0 || dot !== token.lastIndexOf(".")) return { ok: false, reason: "bad" };
  const body = token.slice(0, dot);
  const mac = token.slice(dot + 1);
  let macBytes;
  let bodyBytes;
  try {
    macBytes = b64uDecode(mac);
    bodyBytes = b64uDecode(body);
  } catch {
    return { ok: false, reason: "bad" };
  }
  let ok = false;
  try {
    ok = await crypto.subtle.verify("HMAC", await hmacKey(secret), source(macBytes), source(utf8(body)));
  } catch {
    ok = false;
  }
  if (!ok) return { ok: false, reason: "bad" };
  let payload;
  try {
    payload = JSON.parse(new TextDecoder().decode(bodyBytes));
  } catch {
    return { ok: false, reason: "bad" };
  }
  if (!payload || payload.v !== 1) return { ok: false, reason: "bad" };
  if (!payload.iid || !payload.nonce || !payload.lh || !payload.exe_pub || !Number.isInteger(payload.port)) {
    return { ok: false, reason: "bad" };
  }
  if (!payload.exp || payload.exp < now2) return { ok: false, reason: "expired" };
  return { ok: true, payload };
}

// src/tiktok.ts
function logTikTok(code, message, requestId, secrets) {
  console.warn(JSON.stringify({ code, message: redact(message, secrets), request_id: requestId }));
}
async function callTikTok(url, body, secrets, accessToken = "") {
  const headers = {
    "content-type": "application/json",
    accept: "application/json"
  };
  if (accessToken) headers["Access-Token"] = accessToken;
  let response;
  try {
    response = await fetch(url, {
      method: "POST",
      headers,
      body: JSON.stringify(body),
      redirect: "manual"
    });
  } catch {
    const fail = { ok: false, code: "network", message: "network", request_id: "" };
    logTikTok(fail.code, fail.message, fail.request_id, secrets);
    return fail;
  }
  if (response.status >= 300 && response.status < 400) {
    const fail = { ok: false, code: "redirect", message: "redirect", request_id: "" };
    logTikTok(fail.code, fail.message, fail.request_id, secrets);
    return fail;
  }
  let payload = {};
  try {
    const parsed = await response.json();
    if (parsed && typeof parsed === "object") payload = parsed;
  } catch {
    const fail = { ok: false, code: String(response.status || "http"), message: "not json", request_id: "" };
    logTikTok(fail.code, fail.message, fail.request_id, secrets);
    return fail;
  }
  const data = payload.data && typeof payload.data === "object" ? payload.data : {};
  const echoed = [String(data.access_token || ""), String(data.auth_code || ""), accessToken].filter((item) => item.length >= 6);
  const code = payload.code;
  const requestId = String(payload.request_id || "");
  const message = String(payload.message || "");
  if (code !== 0 && code !== "0") {
    const fail = { ok: false, code: String(code ?? response.status), message, request_id: requestId };
    logTikTok(fail.code, fail.message, fail.request_id, [...secrets, ...echoed]);
    return fail;
  }
  const ids = Array.isArray(data.advertiser_ids) ? data.advertiser_ids.map((item) => String(item)) : [];
  const scope = Array.isArray(data.scope) ? data.scope.map((item) => Number(item)).filter((item) => Number.isFinite(item)) : [];
  return {
    ok: true,
    access_token: String(data.access_token || ""),
    advertiser_ids: ids,
    scope,
    request_id: requestId
  };
}
function exchange(apiBase, appId, secret, authCode) {
  const root = apiBase.replace(/\/+$/, "");
  return callTikTok(
    `${root}/oauth2/access_token/`,
    { app_id: appId, secret, auth_code: authCode },
    [secret, authCode]
  );
}
function revoke(apiBase, appId, secret, accessToken) {
  const root = apiBase.replace(/\/+$/, "");
  return callTikTok(
    `${root}/oauth2/revoke_token/`,
    { app_id: appId, secret, access_token: accessToken },
    [secret, accessToken],
    accessToken
  );
}

// src/index.ts
function withHeaders(response) {
  const headers = new Headers(response.headers);
  headers.set("Cache-Control", "no-store");
  headers.set("Referrer-Policy", "no-referrer");
  headers.set("X-Frame-Options", "DENY");
  headers.set("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'");
  return new Response(response.body, { status: response.status, headers });
}
function json(data, status = 200) {
  return withHeaders(
    new Response(JSON.stringify(data), {
      status,
      headers: { "content-type": "application/json; charset=utf-8" }
    })
  );
}
function methodNotAllowed(allowHeader) {
  const response = json({ ok: false, error: "method_not_allowed" }, 405);
  const headers = new Headers(response.headers);
  headers.set("Allow", allowHeader);
  return new Response(response.body, { status: 405, headers });
}
function bounds(env) {
  const min = Number(env.PORT_MIN);
  const max = Number(env.PORT_MAX);
  return {
    min: Number.isInteger(min) ? min : 1024,
    max: Number.isInteger(max) ? max : 65535
  };
}
function portOk(port, env) {
  const { min, max } = bounds(env);
  return port >= min && port <= max && port <= 65535;
}
function parseStart(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const body = raw;
  if (typeof body.license !== "string" || body.license.length < 10 || body.license.length > 8e3) return null;
  if (typeof body.installation_id !== "string" || !/^[\w-]{1,128}$/.test(body.installation_id)) return null;
  if (typeof body.exe_pub !== "string" || body.exe_pub.length > 200) return null;
  if (typeof body.nonce !== "string" || body.nonce.length < 22 || body.nonce.length > 200) return null;
  if (typeof body.port !== "number" || !Number.isInteger(body.port)) return null;
  let point;
  let nonce;
  try {
    point = b64uDecode(body.exe_pub);
    nonce = b64uDecode(body.nonce);
  } catch {
    return null;
  }
  if (point.length !== 65 || point[0] !== 4 || nonce.length < 16) return null;
  return {
    license: body.license.trim(),
    installation_id: body.installation_id,
    exe_pub: body.exe_pub,
    port: body.port,
    nonce: body.nonce
  };
}
var signingKeyCache = null;
var signingKeyRaw = "";
async function signingKey(env) {
  if (!env.BROKER_SIGNING_KEY) return null;
  if (signingKeyCache && signingKeyRaw === env.BROKER_SIGNING_KEY) return signingKeyCache;
  try {
    const key = await crypto.subtle.importKey("pkcs8", source(b64Decode(env.BROKER_SIGNING_KEY)), { name: "Ed25519" }, false, ["sign"]);
    signingKeyCache = key;
    signingKeyRaw = env.BROKER_SIGNING_KEY;
    return key;
  } catch {
    return null;
  }
}
function finishLocation(port, params) {
  const url = new URL(`http://localhost:${port}/broker/finish`);
  for (const [key, value] of Object.entries(params)) url.searchParams.set(key, value);
  return url.toString();
}
function redirect2(location) {
  return withHeaders(new Response(null, { status: 302, headers: { Location: location } }));
}
function callbackError(state, error, requestId) {
  return redirect2(finishLocation(state.port, { error, rid: requestId, n: state.nonce }));
}
var PLACEHOLDER_APP_ID = "0000000000000000000";
function appIdConfigured(env) {
  const id = (env.TIKTOK_APP_ID || "").trim();
  return Boolean(id) && id !== PLACEHOLDER_APP_ID;
}
function clientIp(request) {
  return (request.headers.get("cf-connecting-ip") || "unknown").slice(0, 200);
}
function gate(env, binding) {
  return env.RATE_LIMIT_BACKEND === "memory" ? void 0 : binding;
}
async function readJson(request) {
  const declared = Number(request.headers.get("content-length") || 0);
  if (declared > 65536) return "too-big";
  const raw = await request.text();
  if (raw.length > 65536) return "too-big";
  try {
    return JSON.parse(raw);
  } catch {
    return "bad";
  }
}
function redirectUri(request, env) {
  const configured = (env.TIKTOK_REDIRECT_URI || "").trim();
  if (configured) return configured;
  return new URL("/oauth/callback", request.url).toString();
}
async function start(request, env) {
  const parsed = await readJson(request);
  if (parsed === "too-big" || parsed === "bad") return json({ ok: false, error: "bad_request" }, 400);
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return json({ ok: false, error: "bad_request" }, 400);
  const licenseText = parsed.license;
  if (typeof licenseText !== "string" || !licenseText.trim()) return json({ ok: false, error: "license" }, 403);
  if (!appIdConfigured(env)) return json({ ok: false, error: "app_id" }, 503);
  const body = parseStart(parsed);
  if (!body) return json({ ok: false, error: "bad_request" }, 400);
  if (!await allow(gate(env, env.RL_IP_START), "ip-start", clientIp(request), 20, 60)) {
    return json({ ok: false, error: "rate_limited" }, 429);
  }
  const license = await verifyLicense(body.license, env.LICENSE_PUBLIC_KEY, body.installation_id, env.REVOKED_LICENSES);
  if (!license.ok) return json({ ok: false, error: "license" }, 403);
  if (!await allow(gate(env, env.RL_START), "start", body.installation_id, 10, 60)) {
    return json({ ok: false, error: "rate_limited" }, 429);
  }
  if (!portOk(body.port, env)) return json({ ok: false, error: "bad_port" }, 400);
  const exp = Math.floor(Date.now() / 1e3) + 900;
  const payload = {
    v: 1,
    iid: body.installation_id,
    port: body.port,
    exe_pub: body.exe_pub,
    nonce: body.nonce,
    lh: license.hash,
    exp
  };
  let authorize;
  try {
    authorize = new URL(env.TIKTOK_AUTH_BASE);
  } catch {
    return json({ ok: false, error: "error" }, 500);
  }
  const state = await issueState(payload, env.STATE_HMAC_KEY);
  authorize.searchParams.set("app_id", env.TIKTOK_APP_ID);
  authorize.searchParams.set("redirect_uri", redirectUri(request, env));
  authorize.searchParams.set("state", state);
  return json({ authorize_url: authorize.toString() });
}
async function callback(request, env) {
  const url = new URL(request.url);
  const authCode = url.searchParams.get("auth_code") || url.searchParams.get("code") || "";
  const stateToken = url.searchParams.get("state") || "";
  if (!authCode || !stateToken) return json({ ok: false, error: "bad_request" }, 400);
  const state = await readState(stateToken, env.STATE_HMAC_KEY);
  if (!state.ok) return json({ ok: false, error: state.reason === "expired" ? "state_expired" : "bad_state" }, 400);
  let revoked;
  try {
    const parsed = JSON.parse(env.REVOKED_LICENSES || "[]");
    if (!Array.isArray(parsed)) return json({ ok: false, error: "revoked" }, 403);
    revoked = new Set(parsed.map((item) => String(item).toLowerCase()));
  } catch {
    return json({ ok: false, error: "revoked" }, 403);
  }
  if (revoked.has(state.payload.lh.toLowerCase())) return json({ ok: false, error: "revoked" }, 403);
  const ip2 = clientIp(request);
  if (!await allow(gate(env, env.RL_CALLBACK), "callback", ip2, 20, 60)) return json({ ok: false, error: "rate_limited" }, 429);
  const traded = await exchange(env.TIKTOK_API_BASE, env.TIKTOK_APP_ID, env.TIKTOK_APP_SECRET, authCode);
  if (!traded.ok || !traded.access_token) {
    const code = traded.ok ? "empty" : traded.code;
    const rid = traded.ok ? "" : traded.request_id;
    return callbackError(state.payload, code, rid);
  }
  const key = await signingKey(env);
  if (!key) return json({ ok: false, error: "error" }, 500);
  const payload = {
    access_token: traded.access_token,
    advertiser_ids: traded.advertiser_ids,
    scope: traded.scope,
    nonce: state.payload.nonce,
    iid: state.payload.iid,
    iat: Math.floor(Date.now() / 1e3)
  };
  const sealed = await seal(payload, b64uDecode(state.payload.exe_pub), key);
  return redirect2(finishLocation(state.payload.port, { r: sealed.r, sig: sealed.sig, n: sealed.n }));
}
async function revoke2(request, env) {
  const parsed = await readJson(request);
  if (parsed === "too-big" || parsed === "bad" || !parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    return json({ ok: false, error: "bad_request" }, 400);
  }
  const body = parsed;
  if (typeof body.license !== "string" || typeof body.installation_id !== "string" || typeof body.access_token !== "string") {
    return json({ ok: false, error: "bad_request" }, 400);
  }
  if (!/^[\w-]{1,128}$/.test(body.installation_id) || body.access_token.length < 8 || body.access_token.length > 4096) {
    return json({ ok: false, error: "bad_request" }, 400);
  }
  if (!appIdConfigured(env)) return json({ ok: false, error: "app_id" }, 503);
  if (!await allow(gate(env, env.RL_IP_REVOKE), "ip-revoke", clientIp(request), 5, 60)) {
    return json({ ok: false, error: "rate_limited" }, 429);
  }
  const license = await verifyLicense(body.license, env.LICENSE_PUBLIC_KEY, body.installation_id, env.REVOKED_LICENSES);
  if (!license.ok) return json({ ok: false, error: "license" }, 403);
  if (!await allow(gate(env, env.RL_REVOKE), "revoke", body.installation_id, 5, 60)) {
    return json({ ok: false, error: "rate_limited" }, 429);
  }
  const result = await revoke(env.TIKTOK_API_BASE, env.TIKTOK_APP_ID, env.TIKTOK_APP_SECRET, body.access_token);
  const code = result.ok ? 0 : /^-?\d+$/.test(result.code) ? Number(result.code) : result.code;
  return json({ ok: result.ok, code, request_id: result.ok ? result.request_id : result.request_id });
}
async function activateRoute(request, env) {
  const parsed = await readJson(request);
  if (parsed === "too-big" || parsed === "bad" || !parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    return json({ ok: false, error: "bad_request" }, 400);
  }
  const body = parsed;
  if (typeof body.key !== "string" || typeof body.installation_id !== "string" || body.key.length > 64) {
    return json({ ok: false, error: "bad_request" }, 400);
  }
  if (!await allow(gate(env, env.RL_ACTIVATE), "activate", clientIp(request), 10, 60)) {
    return json({ ok: false, error: "rate_limited" }, 429);
  }
  const result = await activate(env, body.key, body.installation_id, body.email);
  if (!result.ok) return json({ ok: false, error: result.error }, result.status);
  return json({ ok: true, license: result.license, tier: result.tier, exp: result.exp, customer: result.customer });
}
function route(pathname) {
  if (pathname.length > 1 && pathname.endsWith("/")) return pathname.slice(0, -1);
  return pathname;
}
var index_default = {
  async fetch(request, env) {
    try {
      const path = route(new URL(request.url).pathname);
      if (path === "/healthz") {
        if (request.method !== "GET") return methodNotAllowed("GET");
        return json({ ok: true, version: VERSION, app_id_configured: appIdConfigured(env) });
      }
      if (path === "/oauth/start") {
        if (request.method !== "POST") return methodNotAllowed("POST");
        return await start(request, env);
      }
      if (path === "/oauth/callback") {
        if (request.method !== "GET") return methodNotAllowed("GET");
        return await callback(request, env);
      }
      if (path === "/token/revoke") {
        if (request.method !== "POST") return methodNotAllowed("POST");
        return await revoke2(request, env);
      }
      if (path === "/license/activate") {
        if (request.method !== "POST") return methodNotAllowed("POST");
        return await activateRoute(request, env);
      }
      const accountResponse = await handleAccounts(request, env, path);
      if (accountResponse) return accountResponse;
      return json({ ok: false, error: "not_found" }, 404);
    } catch {
      return json({ ok: false, error: "error" }, 500);
    }
  }
};
export {
  index_default as default
};
