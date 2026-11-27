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
async function verifyLicense(token, pem, iid, revokedRaw, now = Math.floor(Date.now() / 1e3)) {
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
  if (exp && exp < now) return { ok: false, reason: "expired" };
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
async function readRow(db, key) {
  return await db.prepare("SELECT * FROM license_keys WHERE key = ?").bind(key).first();
}
async function activate(env, rawKey, iid, rawEmail = "", now = Math.floor(Date.now() / 1e3)) {
  const key = normalizeKey(rawKey);
  if (!KEY_RE.test(key)) return { ok: false, error: "key_format", status: 400 };
  if (!IID_RE.test(iid)) return { ok: false, error: "bad_request", status: 400 };
  const email = normalizeEmail(rawEmail);
  if (!email) return { ok: false, error: "email_invalid", status: 400 };
  const db = env.LICENSE_DB;
  const der = await licenseKey(env);
  if (!db || !der) return { ok: false, error: "not_configured", status: 503 };
  let row = await readRow(db, key);
  if (!row) return { ok: false, error: "key_unknown", status: 404 };
  if (row.revoked) return { ok: false, error: "key_revoked", status: 403 };
  if (!row.installation_id) {
    const days = Math.max(1, Number(row.days) || 30);
    await db.prepare(
      "UPDATE license_keys SET installation_id = ?, activated_at = ?, exp = ?, email = ? WHERE key = ? AND installation_id IS NULL"
    ).bind(iid, now, now + days * 86400, email, key).run();
    row = await readRow(db, key);
    if (!row) return { ok: false, error: "key_unknown", status: 404 };
  }
  if (row.installation_id !== iid) return { ok: false, error: "key_used", status: 409 };
  if (!row.email) {
    await db.prepare("UPDATE license_keys SET email = ? WHERE key = ? AND email IS NULL").bind(email, key).run();
    row.email = email;
  }
  const exp = Number(row.exp) || 0;
  if (exp && exp < now) return { ok: false, error: "key_expired", status: 403 };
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

// src/env.ts
var VERSION = "1";

// src/ratelimit.ts
var hits = /* @__PURE__ */ new Map();
function memoryAllow(bucket, key, limit, windowMs, now = Date.now()) {
  const id = `${bucket}\0${key.slice(0, 200)}`;
  const start2 = now - windowMs;
  const recent = (hits.get(id) || []).filter((stamp) => stamp > start2);
  if (recent.length >= limit) {
    hits.set(id, recent);
    return false;
  }
  recent.push(now);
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
async function readState(token, secret, now = Math.floor(Date.now() / 1e3)) {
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
  if (!payload.exp || payload.exp < now) return { ok: false, reason: "expired" };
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
function redirect(location) {
  return withHeaders(new Response(null, { status: 302, headers: { Location: location } }));
}
function callbackError(state, error, requestId) {
  return redirect(finishLocation(state.port, { error, rid: requestId, n: state.nonce }));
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
  const ip = clientIp(request);
  if (!await allow(gate(env, env.RL_CALLBACK), "callback", ip, 20, 60)) return json({ ok: false, error: "rate_limited" }, 429);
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
  return redirect(finishLocation(state.payload.port, { r: sealed.r, sig: sealed.sig, n: sealed.n }));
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
      return json({ ok: false, error: "not_found" }, 404);
    } catch {
      return json({ ok: false, error: "error" }, 500);
    }
  }
};
export {
  index_default as default
};
