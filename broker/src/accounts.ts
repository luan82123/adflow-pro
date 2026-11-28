import { b64Decode, b64Encode, b64uEncode, pemToDer, sha256Hex, source, utf8 } from "./codec";
import type { D1Like, Env } from "./env";
import { signLicense, TIER_FEATURES } from "./license";
import { allow } from "./ratelimit";

/**
 * Tài khoản AdFlow online.
 * - Khách tự đăng ký trên web (email + mật khẩu). Chưa có gói cho tới khi người bán cấp trong trang /admin.
 * - App đăng nhập bằng email + mật khẩu → nhận license adflow1 gắn máy (như kích hoạt key),
 *   hạn license ngắn (tối đa LICENSE_WINDOW) và app tự làm mới bằng refresh token của máy.
 *   Nhờ vậy gia hạn/khoá/gỡ máy trên web có hiệu lực trong vài ngày, không cần gửi key mới.
 */

const EMAIL_RE = /^[^\s@<>"',;]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$/;
export const IID_RE = /^[0-9a-f]{32}$/;
const PBKDF2_ITER = 100000; // tối đa của Workers WebCrypto
const USER_SESSION_DAYS = 30;
const ADMIN_SESSION_HOURS = 12;
export const LICENSE_WINDOW = 7 * 86400;
export const TIERS = ["basic", "pro", "agency", "ai"] as const;
export const TIER_LABEL: Record<string, string> = { basic: "Basic", pro: "Pro", agency: "Agency", ai: "AI" };
const TIER_ACCOUNT_CAP: Record<string, number> = { basic: 5, pro: 0, agency: 0, ai: 0 };
/** Liên hệ người bán khi biến SELLER_CONTACT của Worker để trống. */
export const DEFAULT_CONTACT = "Liên hệ người bán qua Zalo 0775434989 để kích hoạt gói.";
export function contactOf(env: Env): string {
  return (env.SELLER_CONTACT || "").trim() || DEFAULT_CONTACT;
}

export interface Account {
  id: number;
  email: string;
  pass_hash: string;
  name: string | null;
  phone: string | null;
  tier: string | null;
  exp: number | null;
  max_devices: number;
  disabled: number;
  note: string | null;
  created_at: number;
}

export interface Device {
  account_id: number;
  installation_id: string;
  label: string | null;
  refresh_hash: string | null;
  first_seen: number;
  last_seen: number;
}

export function now(): number {
  return Math.floor(Date.now() / 1000);
}

export function normalizeEmail(raw: unknown): string {
  const email = String(raw ?? "").trim().toLowerCase();
  return email.length <= 254 && EMAIL_RE.test(email) ? email : "";
}

export function clean(raw: unknown, max: number): string {
  return String(raw ?? "").replace(/[\x00-\x1f\x7f]/g, " ").trim().slice(0, max);
}

export function randomToken(bytes = 32): string {
  return b64uEncode(crypto.getRandomValues(new Uint8Array(bytes)));
}

async function pbkdf2(password: string, salt: Uint8Array, iterations: number): Promise<Uint8Array> {
  const key = await crypto.subtle.importKey("raw", source(utf8(password)), "PBKDF2", false, ["deriveBits"]);
  const bits = await crypto.subtle.deriveBits({ name: "PBKDF2", hash: "SHA-256", salt: source(salt), iterations }, key, 256);
  return new Uint8Array(bits);
}

export async function hashPassword(password: string): Promise<string> {
  const salt = crypto.getRandomValues(new Uint8Array(16));
  const hash = await pbkdf2(password, salt, PBKDF2_ITER);
  return `pbkdf2-sha256$${PBKDF2_ITER}$${b64Encode(salt)}$${b64Encode(hash)}`;
}

function sameBytes(a: Uint8Array, b: Uint8Array): boolean {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a[i] ^ b[i];
  return diff === 0;
}

export async function verifyPassword(password: string, stored: string): Promise<boolean> {
  const parts = String(stored || "").split("$");
  if (parts.length !== 4 || parts[0] !== "pbkdf2-sha256") return false;
  const iterations = Number(parts[1]);
  if (!Number.isInteger(iterations) || iterations < 10000 || iterations > PBKDF2_ITER) return false;
  try {
    const got = await pbkdf2(password, b64Decode(parts[2]), iterations);
    return sameBytes(got, b64Decode(parts[3]));
  } catch {
    return false;
  }
}

export function passwordProblem(password: string, again: string | null, email: string): string {
  if (password.length < 8) return "Mật khẩu cần ít nhất 8 ký tự.";
  if (password.length > 128) return "Mật khẩu quá dài.";
  if (again !== null && password !== again) return "Hai lần nhập mật khẩu không khớp.";
  const local = email.split("@")[0].toLowerCase();
  if (local.length >= 4 && password.toLowerCase().includes(local)) return "Mật khẩu không được chứa phần đầu email.";
  return "";
}

// ---------- DB ----------

export function db(env: Env): D1Like {
  if (!env.LICENSE_DB) throw new Error("no_db");
  return env.LICENSE_DB;
}

export async function accountByEmail(env: Env, email: string): Promise<Account | null> {
  return (await db(env).prepare("SELECT * FROM accounts WHERE email = ?").bind(email).first()) as Account | null;
}

export async function accountById(env: Env, id: number): Promise<Account | null> {
  return (await db(env).prepare("SELECT * FROM accounts WHERE id = ?").bind(id).first()) as Account | null;
}

export async function devicesOf(env: Env, accountId: number): Promise<Device[]> {
  const rows = await db(env).prepare("SELECT * FROM account_devices WHERE account_id = ? ORDER BY first_seen").bind(accountId).all();
  return (rows.results || []) as Device[];
}

export type PlanState = "active" | "no_plan" | "expired" | "disabled";

export function planState(acc: Account, at = now()): PlanState {
  if (acc.disabled) return "disabled";
  if (!acc.tier || !TIER_FEATURES[acc.tier]) return "no_plan";
  if (acc.exp && acc.exp < at) return "expired";
  return "active";
}

// ---------- sessions (cookie) ----------

const USER_COOKIE = "af_s";
const ADMIN_COOKIE = "af_a";

function readCookie(request: Request, name: string): string {
  const raw = request.headers.get("cookie") || "";
  for (const part of raw.split(";")) {
    const [k, ...v] = part.trim().split("=");
    if (k === name) return v.join("=");
  }
  return "";
}

function cookie(name: string, value: string, maxAge: number): string {
  return `${name}=${value}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=${maxAge}`;
}

async function newSession(env: Env, kind: "user" | "admin", accountId: number, seconds: number): Promise<string> {
  const token = randomToken();
  await db(env)
    .prepare("INSERT INTO web_sessions (token_hash, kind, account_id, exp) VALUES (?, ?, ?, ?)")
    .bind(await sha256Hex(token), kind, accountId, now() + seconds)
    .run();
  await db(env).prepare("DELETE FROM web_sessions WHERE exp < ?").bind(now()).run();
  return token;
}

async function sessionAccount(env: Env, request: Request, kind: "user" | "admin"): Promise<number | null> {
  const token = readCookie(request, kind === "user" ? USER_COOKIE : ADMIN_COOKIE);
  if (!token || token.length > 100) return null;
  const row = (await db(env)
    .prepare("SELECT account_id, exp FROM web_sessions WHERE token_hash = ? AND kind = ?")
    .bind(await sha256Hex(token), kind)
    .first()) as { account_id: number; exp: number } | null;
  if (!row || row.exp < now()) return null;
  return Number(row.account_id);
}

async function endSession(env: Env, request: Request, kind: "user" | "admin"): Promise<void> {
  const token = readCookie(request, kind === "user" ? USER_COOKIE : ADMIN_COOKIE);
  if (token) await db(env).prepare("DELETE FROM web_sessions WHERE token_hash = ?").bind(await sha256Hex(token)).run();
}

// ---------- HTML ----------

export function esc(value: unknown): string {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

const CSS = `*{box-sizing:border-box}body{margin:0;font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:#f3f4f6;color:#161823}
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

export function page(title: string, body: string, nav = ""): Response {
  const html = `<!doctype html><html lang="vi"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>${esc(title)} · AdFlow Pro</title><style>${CSS}</style></head><body>
<header><a class="brand" href="/">Ad<span>Flow</span> Pro</a><nav>${nav}</nav></header><main>${body}</main></body></html>`;
  return new Response(html, {
    headers: {
      "content-type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
      "Referrer-Policy": "same-origin",
      "X-Frame-Options": "DENY",
      "X-Content-Type-Options": "nosniff",
      "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
    },
  });
}

export function redirect(location: string, setCookie?: string): Response {
  const headers = new Headers({ Location: location, "Cache-Control": "no-store" });
  if (setCookie) headers.append("Set-Cookie", setCookie);
  return new Response(null, { status: 303, headers });
}

export function msg(kind: "err" | "ok", text: string): string {
  return text ? `<div class="msg ${kind}" role="${kind === "err" ? "alert" : "status"}">${esc(text)}</div>` : "";
}

export function dateVN(ts: number | null): string {
  if (!ts) return "Không hết hạn";
  const d = new Date((ts + 7 * 3600) * 1000);
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(d.getUTCDate())}/${p(d.getUTCMonth() + 1)}/${d.getUTCFullYear()}`;
}

function planBadge(acc: Account): string {
  const state = planState(acc);
  const name = esc(TIER_LABEL[acc.tier || ""] || acc.tier || "");
  if (state === "active") return `<span class="badge b-on">${name} · hạn ${esc(dateVN(acc.exp))}</span>`;
  if (state === "expired") return `<span class="badge b-err">${name} · hết hạn ${esc(dateVN(acc.exp))}</span>`;
  if (state === "disabled") return `<span class="badge b-err">Đã khoá</span>`;
  return `<span class="badge b-off">Chưa có gói</span>`;
}

export async function form(request: Request): Promise<URLSearchParams> {
  const text = (await request.text()).slice(0, 20000);
  return new URLSearchParams(text);
}

/** Chặn CSRF: POST từ web phải cùng origin. */
export function sameOrigin(request: Request): boolean {
  const origin = request.headers.get("origin");
  const host = new URL(request.url).origin;
  if (origin) return origin === host;
  const referer = request.headers.get("referer");
  return !!referer && (referer === host || referer.startsWith(host + "/"));
}

export function ip(request: Request): string {
  return (request.headers.get("cf-connecting-ip") || "unknown").slice(0, 100);
}

export async function limited(env: Env, bucket: string, key: string, limit = 10): Promise<boolean> {
  const binding = env.RATE_LIMIT_BACKEND === "memory" ? undefined : env.RL_ACTIVATE;
  return !(await allow(binding, bucket, `${bucket}:${key}`, limit, 60));
}

function userNav(signedIn: boolean): string {
  return signedIn
    ? `<a href="/tai-khoan">Tài khoản</a><form method="post" action="/dang-xuat" style="margin:0"><button class="btn2 small">Đăng xuất</button></form>`
    : `<a href="/dang-nhap">Đăng nhập</a><a href="/dang-ky">Đăng ký</a>`;
}

// ---------- trang khách ----------

function home(env: Env, signedIn: boolean): Response {
  const links = [
    env.DOWNLOAD_WINDOWS ? `<a class="btn" href="${esc(env.DOWNLOAD_WINDOWS)}">Tải cho Windows</a>` : "",
    env.DOWNLOAD_MAC ? `<a class="btn btn2" href="${esc(env.DOWNLOAD_MAC)}">Tải cho Mac</a>` : "",
  ]
    .filter(Boolean)
    .join(" ");
  const actions = signedIn
    ? `<a class="btn" href="/tai-khoan">Vào tài khoản</a>`
    : `<a class="btn" href="/dang-ky">Đăng ký tài khoản</a><a class="btn btn2" href="/dang-nhap">Đăng nhập</a>`;
  return page(
    "Trang chủ",
    `<div class="card hero"><h1>AdFlow Pro</h1><p class="sub">Tạo quảng cáo TikTok hàng loạt cho nhiều tài khoản quảng cáo, từ một mẫu.</p>
<div class="row" style="justify-content:center">${actions}</div>${links ? `<div class="row" style="justify-content:center;margin-top:20px">${links}</div>` : ""}</div>
<div class="card"><h2>Bắt đầu thế nào?</h2><ol><li>Đăng ký tài khoản ở trang này.</li><li>Liên hệ người bán qua Zalo <b>0775434989</b> để kích hoạt gói cho tài khoản.</li>
<li>Cài AdFlow Pro, mở app, đăng nhập bằng email và mật khẩu vừa đăng ký.</li></ol></div>`,
    userNav(signedIn),
  );
}

function registerForm(error = "", values: Record<string, string> = {}): Response {
  return page(
    "Đăng ký",
    `<div class="card narrow"><h1>Đăng ký tài khoản</h1><p class="sub">Dùng email này để đăng nhập app AdFlow Pro.</p>${msg("err", error)}
<form method="post" action="/dang-ky">
<label for="email">Email</label><input id="email" name="email" type="email" autocomplete="email" required value="${esc(values.email)}">
<label for="name">Họ tên</label><input id="name" name="name" autocomplete="name" maxlength="100" value="${esc(values.name)}">
<label for="phone">Số điện thoại / Zalo</label><input id="phone" name="phone" autocomplete="tel" maxlength="30" value="${esc(values.phone)}">
<label for="password">Mật khẩu (ít nhất 8 ký tự)</label><input id="password" name="password" type="password" autocomplete="new-password" required minlength="8">
<label for="again">Nhập lại mật khẩu</label><input id="again" name="again" type="password" autocomplete="new-password" required minlength="8">
<p style="margin-top:18px"><button>Đăng ký</button></p></form>
<p class="muted">Đã có tài khoản? <a href="/dang-nhap">Đăng nhập</a></p></div>`,
    userNav(false),
  );
}

function loginForm(error = "", email = ""): Response {
  return page(
    "Đăng nhập",
    `<div class="card narrow"><h1>Đăng nhập</h1>${msg("err", error)}
<form method="post" action="/dang-nhap">
<label for="email">Email</label><input id="email" name="email" type="email" autocomplete="email" required value="${esc(email)}">
<label for="password">Mật khẩu</label><input id="password" name="password" type="password" autocomplete="current-password" required>
<p style="margin-top:18px"><button>Đăng nhập</button></p></form>
<p class="muted">Chưa có tài khoản? <a href="/dang-ky">Đăng ký</a>. Quên mật khẩu? Liên hệ người bán để đặt lại.</p></div>`,
    userNav(false),
  );
}

async function register(request: Request, env: Env): Promise<Response> {
  const data = await form(request);
  const values = { email: clean(data.get("email"), 254), name: clean(data.get("name"), 100), phone: clean(data.get("phone"), 30) };
  if (await limited(env, "register", ip(request), 5)) return registerForm("Thử lại sau 1 phút.", values);
  const email = normalizeEmail(values.email);
  if (!email) return registerForm("Email không hợp lệ.", values);
  const password = String(data.get("password") || "");
  const problem = passwordProblem(password, String(data.get("again") || ""), email);
  if (problem) return registerForm(problem, values);
  if (await accountByEmail(env, email)) return registerForm("Email này đã có tài khoản. Hãy đăng nhập.", values);
  await db(env)
    .prepare("INSERT INTO accounts (email, pass_hash, name, phone, max_devices, disabled, created_at) VALUES (?, ?, ?, ?, 1, 0, ?)")
    .bind(email, await hashPassword(password), values.name || null, values.phone || null, now())
    .run();
  const acc = await accountByEmail(env, email);
  if (!acc) return registerForm("Chưa tạo được tài khoản. Thử lại.", values);
  const token = await newSession(env, "user", acc.id, USER_SESSION_DAYS * 86400);
  return redirect("/tai-khoan?moi=1", cookie(USER_COOKIE, token, USER_SESSION_DAYS * 86400));
}

async function login(request: Request, env: Env): Promise<Response> {
  const data = await form(request);
  const email = normalizeEmail(data.get("email"));
  if (await limited(env, "weblogin", ip(request))) return loginForm("Thử lại sau 1 phút.", email);
  const acc = email ? await accountByEmail(env, email) : null;
  if (!acc || !(await verifyPassword(String(data.get("password") || ""), acc.pass_hash))) {
    return loginForm("Email hoặc mật khẩu không đúng.", email);
  }
  const token = await newSession(env, "user", acc.id, USER_SESSION_DAYS * 86400);
  return redirect("/tai-khoan", cookie(USER_COOKIE, token, USER_SESSION_DAYS * 86400));
}

async function accountPage(request: Request, env: Env, notice = "", error = ""): Promise<Response> {
  const id = await sessionAccount(env, request, "user");
  if (!id) return redirect("/dang-nhap");
  const acc = await accountById(env, id);
  if (!acc) return redirect("/dang-nhap");
  if (new URL(request.url).searchParams.get("moi")) notice = notice || "Đã tạo tài khoản.";
  const devices = await devicesOf(env, acc.id);
  const state = planState(acc);
  const contact = esc(contactOf(env));
  const planHelp =
    state === "active"
      ? `Mở app AdFlow Pro và đăng nhập bằng <b>${esc(acc.email)}</b>.`
      : state === "no_plan"
        ? `Tài khoản chưa có gói. ${contact}`
        : state === "expired"
          ? `Gói đã hết hạn. ${contact}`
          : `Tài khoản đang bị khoá. ${contact}`;
  const rows = devices.length
    ? devices
        .map(
          (d) => `<tr><td>${esc(d.label || "Máy tính")}<div class="muted">Mã máy ${esc(d.installation_id.slice(0, 8))}</div></td>
<td>${esc(dateVN(d.first_seen))}</td><td>${esc(dateVN(d.last_seen))}</td>
<td><form method="post" action="/tai-khoan/go-may"><input type="hidden" name="iid" value="${esc(d.installation_id)}">
<button class="btn2 small">Gỡ máy này</button></form></td></tr>`,
        )
        .join("")
    : `<tr><td colspan="4" class="muted">Chưa có máy nào đăng nhập.</td></tr>`;
  return page(
    "Tài khoản",
    `${msg("ok", notice)}${msg("err", error)}
<div class="card"><h1>${esc(acc.name || acc.email)}</h1><p class="sub">${esc(acc.email)}</p>
<p>Gói: ${planBadge(acc)}</p><p>${planHelp}</p></div>
<div class="card"><h2>Máy đang dùng (${devices.length}/${acc.max_devices})</h2>
<p class="muted">Đổi máy tính: gỡ máy cũ ở đây rồi đăng nhập app trên máy mới. Máy đã gỡ sẽ dừng trong vài ngày.</p>
<table><thead><tr><th>Máy</th><th>Lần đầu</th><th>Gần nhất</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>
<div class="card narrow" style="margin-left:0"><h2>Đổi mật khẩu</h2>
<form method="post" action="/tai-khoan/doi-mat-khau"><label for="old">Mật khẩu hiện tại</label><input id="old" name="old" type="password" autocomplete="current-password" required>
<label for="password">Mật khẩu mới</label><input id="password" name="password" type="password" autocomplete="new-password" required minlength="8">
<label for="again">Nhập lại mật khẩu mới</label><input id="again" name="again" type="password" autocomplete="new-password" required minlength="8">
<p style="margin-top:14px"><button>Đổi mật khẩu</button></p></form></div>`,
    userNav(true),
  );
}

async function removeDevice(request: Request, env: Env): Promise<Response> {
  const id = await sessionAccount(env, request, "user");
  if (!id) return redirect("/dang-nhap");
  const iid = String((await form(request)).get("iid") || "");
  await db(env).prepare("DELETE FROM account_devices WHERE account_id = ? AND installation_id = ?").bind(id, iid).run();
  return accountPage(request, env, "Đã gỡ máy. Có thể đăng nhập app trên máy khác.");
}

async function changePassword(request: Request, env: Env): Promise<Response> {
  const id = await sessionAccount(env, request, "user");
  if (!id) return redirect("/dang-nhap");
  const acc = await accountById(env, id);
  if (!acc) return redirect("/dang-nhap");
  const data = await form(request);
  if (!(await verifyPassword(String(data.get("old") || ""), acc.pass_hash))) return accountPage(request, env, "", "Mật khẩu hiện tại không đúng.");
  const password = String(data.get("password") || "");
  const problem = passwordProblem(password, String(data.get("again") || ""), acc.email);
  if (problem) return accountPage(request, env, "", problem);
  await db(env).prepare("UPDATE accounts SET pass_hash = ? WHERE id = ?").bind(await hashPassword(password), id).run();
  return accountPage(request, env, "Đã đổi mật khẩu.");
}

// ---------- quản trị ----------

function adminLoginForm(error = ""): Response {
  return page(
    "Quản trị",
    `<div class="card narrow"><h1>Quản trị AdFlow</h1>${msg("err", error)}
<form method="post" action="/admin/dang-nhap"><label for="email">Email quản trị</label><input id="email" name="email" type="email" required>
<label for="password">Mật khẩu</label><input id="password" name="password" type="password" required autocomplete="current-password">
<p style="margin-top:18px"><button>Đăng nhập</button></p></form></div>`,
  );
}

async function adminLogin(request: Request, env: Env): Promise<Response> {
  const data = await form(request);
  const email = normalizeEmail(data.get("email"));
  if (await limited(env, "adminlogin", ip(request), 5)) return adminLoginForm("Thử lại sau 1 phút.");
  const row = email
    ? ((await db(env).prepare("SELECT id, pass_hash FROM admins WHERE email = ?").bind(email).first()) as { id: number; pass_hash: string } | null)
    : null;
  if (!row || !(await verifyPassword(String(data.get("password") || ""), row.pass_hash))) return adminLoginForm("Sai email hoặc mật khẩu quản trị.");
  const token = await newSession(env, "admin", row.id, ADMIN_SESSION_HOURS * 3600);
  return redirect("/admin", cookie(ADMIN_COOKIE, token, ADMIN_SESSION_HOURS * 3600));
}

const ADMIN_NAV = `<a href="/admin">Khách hàng</a><a href="/admin/bao-loi">Báo lỗi</a><a href="/admin/ban-moi">Bản mới</a><form method="post" action="/admin/dang-xuat" style="margin:0"><button class="btn2 small">Thoát</button></form>`;

async function adminHome(request: Request, env: Env, notice = "", error = ""): Promise<Response> {
  if (!(await sessionAccount(env, request, "admin"))) return adminLoginForm();
  const q = clean(new URL(request.url).searchParams.get("q"), 100).toLowerCase();
  const like = `%${q}%`;
  const rows = ((
    await db(env)
      .prepare(
        "SELECT a.*, (SELECT COUNT(*) FROM account_devices d WHERE d.account_id = a.id) AS devices FROM accounts a " +
          "WHERE (? = '' OR lower(a.email) LIKE ? OR lower(coalesce(a.name,'')) LIKE ? OR coalesce(a.phone,'') LIKE ?) ORDER BY a.created_at DESC LIMIT 300",
      )
      .bind(q, like, like, like)
      .all()
  ).results || []) as (Account & { devices: number })[];
  const tierOptions = (cur: string | null) =>
    `<option value="">Chưa có gói</option>` + TIERS.map((t) => `<option value="${t}"${cur === t ? " selected" : ""}>${TIER_LABEL[t]}</option>`).join("");
  const body = rows
    .map(
      (a) => `<tr><td><b>${esc(a.email)}</b><div class="muted">${esc(a.name || "")} ${esc(a.phone || "")}</div><div class="muted">Đăng ký ${esc(dateVN(a.created_at))}${a.note ? " · " + esc(a.note) : ""}</div></td>
<td>${planBadge(a)}<div class="muted">Máy: ${a.devices}/${a.max_devices}</div></td>
<td><form method="post" action="/admin/tai-khoan" class="row"><input type="hidden" name="id" value="${a.id}">
<select name="tier" aria-label="Gói">${tierOptions(a.tier)}</select>
<select name="days" aria-label="Thời hạn"><option value="">Giữ hạn</option><option value="30">+30 ngày</option><option value="90">+90 ngày</option><option value="180">+180 ngày</option><option value="365">+365 ngày</option><option value="0">Không hết hạn</option></select>
<input name="max_devices" type="number" min="1" max="50" value="${a.max_devices}" style="width:64px" title="Số máy tối đa" aria-label="Số máy tối đa">
<input name="note" value="${esc(a.note || "")}" placeholder="Ghi chú" style="width:130px" aria-label="Ghi chú">
<button class="small" name="action" value="save">Lưu</button>
<button class="btn2 small" name="action" value="reset_devices">Gỡ hết máy</button>
<button class="btn2 small" name="action" value="${a.disabled ? "enable" : "disable"}">${a.disabled ? "Mở khoá" : "Khoá"}</button>
<button class="btn2 small" name="action" value="reset_password">Đặt lại mật khẩu</button></form></td></tr>`,
    )
    .join("");
  return page(
    "Khách hàng",
    `${msg("ok", notice)}${msg("err", error)}<div class="card"><div class="row"><h1 style="margin-right:auto">Khách hàng (${rows.length})</h1>
<form method="get" action="/admin" class="row"><input name="q" value="${esc(q)}" placeholder="Tìm email, tên, SĐT" style="width:240px"><button class="btn2 small">Tìm</button></form></div>
<p class="muted">Cấp gói: chọn gói + số ngày rồi bấm Lưu. «+30 ngày» cộng thêm từ hạn hiện tại (hoặc từ hôm nay nếu đã hết hạn/chưa có gói). App của khách tự nhận gói mới trong vòng 1 ngày, hoặc ngay khi khách đăng nhập lại.</p>
<table><thead><tr><th>Khách</th><th>Gói</th><th>Thao tác</th></tr></thead><tbody>${body || `<tr><td colspan="3" class="muted">Chưa có khách nào.</td></tr>`}</tbody></table></div>`,
    ADMIN_NAV,
  );
}

async function adminUpdate(request: Request, env: Env): Promise<Response> {
  if (!(await sessionAccount(env, request, "admin"))) return adminLoginForm();
  const data = await form(request);
  const id = Number(data.get("id"));
  const acc = Number.isInteger(id) ? await accountById(env, id) : null;
  if (!acc) return adminHome(request, env, "", "Không thấy tài khoản.");
  const action = String(data.get("action") || "save");
  const d = db(env);
  if (action === "reset_devices") {
    await d.prepare("DELETE FROM account_devices WHERE account_id = ?").bind(id).run();
    return adminHome(request, env, `Đã gỡ hết máy của ${acc.email}.`);
  }
  if (action === "disable" || action === "enable") {
    await d.prepare("UPDATE accounts SET disabled = ? WHERE id = ?").bind(action === "disable" ? 1 : 0, id).run();
    return adminHome(request, env, `${action === "disable" ? "Đã khoá" : "Đã mở khoá"} ${acc.email}.`);
  }
  if (action === "reset_password") {
    const temp = randomToken(9).replace(/[-_]/g, "x");
    await d.prepare("UPDATE accounts SET pass_hash = ? WHERE id = ?").bind(await hashPassword(temp), id).run();
    return adminHome(request, env, `Mật khẩu mới của ${acc.email}: ${temp} — gửi cho khách và nhắc khách đổi lại trong trang Tài khoản.`);
  }
  const tier = String(data.get("tier") || "");
  const daysRaw = String(data.get("days") || "");
  const maxDevices = Math.min(50, Math.max(1, Number(data.get("max_devices")) || acc.max_devices || 1));
  const note = clean(data.get("note"), 200);
  const newTier = tier && TIER_FEATURES[tier] ? tier : null;
  if (newTier && !daysRaw && !acc.tier) return adminHome(request, env, "", "Cấp gói lần đầu cần chọn số ngày.");
  const t = now();
  let exp = acc.exp;
  if (daysRaw === "0") exp = 0;
  else if (daysRaw) {
    const days = Math.min(3650, Math.max(1, Number(daysRaw) || 0));
    const base = acc.tier && acc.exp && acc.exp > t ? acc.exp : t;
    exp = base + days * 86400;
  }
  await d
    .prepare("UPDATE accounts SET tier = ?, exp = ?, max_devices = ?, note = ? WHERE id = ?")
    .bind(newTier, newTier ? exp : null, maxDevices, note || null, id)
    .run();
  return adminHome(request, env, `Đã lưu ${acc.email}.`);
}

// ---------- API cho app ----------

export function apiJson(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "content-type": "application/json; charset=utf-8", "Cache-Control": "no-store", "Referrer-Policy": "no-referrer" },
  });
}

let readyFor = "";

async function licenseDer(env: Env): Promise<Uint8Array | null> {
  const raw = (env.LICENSE_SIGNING_KEY || "").trim();
  if (!raw) return null;
  try {
    const der = raw.includes("BEGIN") ? pemToDer(raw) : b64Decode(raw);
    if (readyFor !== raw) {
      await crypto.subtle.importKey("pkcs8", source(der), { name: "Ed25519" }, false, ["sign"]);
      readyFor = raw;
    }
    return der;
  } catch {
    return null;
  }
}

export async function issue(env: Env, acc: Account, iid: string): Promise<{ license: string; exp: number } | null> {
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
      max_ad_accounts: TIER_ACCOUNT_CAP[acc.tier] ?? 0,
      exp,
      installation_id: iid,
      note: `acct:${acc.id}`,
    },
    der,
  );
  return { license, exp };
}

export function planError(state: PlanState): string {
  return state === "no_plan" ? "no_plan" : state === "expired" ? "expired" : "disabled";
}

export async function readBody(request: Request): Promise<Record<string, unknown> | null> {
  const raw = (await request.text()).slice(0, 20000);
  try {
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? (parsed as Record<string, unknown>) : null;
  } catch {
    return null;
  }
}

async function appLogin(request: Request, env: Env): Promise<Response> {
  const body = await readBody(request);
  if (!body) return apiJson({ ok: false, error: "bad_request" }, 400);
  const iid = String(body.installation_id || "");
  if (!IID_RE.test(iid)) return apiJson({ ok: false, error: "bad_request" }, 400);
  if (await limited(env, "applogin", ip(request))) return apiJson({ ok: false, error: "rate_limited" }, 429);
  const email = normalizeEmail(body.email);
  const acc = email ? await accountByEmail(env, email) : null;
  if (!acc || !(await verifyPassword(String(body.password || ""), acc.pass_hash))) return apiJson({ ok: false, error: "bad_credentials" }, 401);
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
    await db(env)
      .prepare("UPDATE account_devices SET refresh_hash = ?, last_seen = ?, label = coalesce(?, label) WHERE account_id = ? AND installation_id = ?")
      .bind(await sha256Hex(refresh), t, label, acc.id, iid)
      .run();
  } else {
    await db(env)
      .prepare("INSERT INTO account_devices (account_id, installation_id, label, refresh_hash, first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?)")
      .bind(acc.id, iid, label, await sha256Hex(refresh), t, t)
      .run();
  }
  const issued = await issue(env, acc, iid);
  if (!issued) return apiJson({ ok: false, error: "not_configured" }, 503);
  return apiJson({ ok: true, license: issued.license, exp: issued.exp, tier: acc.tier, plan_exp: acc.exp || 0, email: acc.email, refresh });
}

async function appRefresh(request: Request, env: Env): Promise<Response> {
  const body = await readBody(request);
  if (!body) return apiJson({ ok: false, error: "bad_request" }, 400);
  const iid = String(body.installation_id || "");
  const refresh = String(body.refresh || "");
  if (!IID_RE.test(iid) || refresh.length < 20 || refresh.length > 100) return apiJson({ ok: false, error: "bad_request" }, 400);
  if (await limited(env, "apprefresh", iid, 20)) return apiJson({ ok: false, error: "rate_limited" }, 429);
  const device = (await db(env)
    .prepare("SELECT * FROM account_devices WHERE installation_id = ? AND refresh_hash = ?")
    .bind(iid, await sha256Hex(refresh))
    .first()) as Device | null;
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

// ---------- báo lỗi từ app + thông báo bản mới ----------

const REPORT_MAX = 200_000;
const VERSION_RE = /^[0-9A-Za-z.+_-]{1,40}$/;

async function appReport(request: Request, env: Env): Promise<Response> {
  if (await limited(env, "appreport", ip(request), 3)) return apiJson({ ok: false, error: "rate_limited" }, 429);
  let body: Record<string, unknown> | null = null;
  try {
    const parsed = JSON.parse((await request.text()).slice(0, REPORT_MAX + 4000));
    body = parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : null;
  } catch {
    body = null;
  }
  if (!body) return apiJson({ ok: false, error: "bad_request" }, 400);
  const iid = String(body.installation_id || "");
  if (!IID_RE.test(iid)) return apiJson({ ok: false, error: "bad_request" }, 400);
  const version = VERSION_RE.test(String(body.version || "")) ? String(body.version) : "";
  const email = normalizeEmail(body.email) || "";
  const note = clean(body.note, 1000);
  const log = String(body.log ?? "").slice(-REPORT_MAX);
  const res = await db(env)
    .prepare("INSERT INTO app_reports (created_at, installation_id, email, version, note, body) VALUES (?, ?, ?, ?, ?, ?)")
    .bind(now(), iid, email, version, note, log)
    .run();
  const id = (res as { meta?: { last_row_id?: number } }).meta?.last_row_id ?? 0;
  // Giữ 500 báo cáo mới nhất.
  await db(env).prepare("DELETE FROM app_reports WHERE id NOT IN (SELECT id FROM app_reports ORDER BY id DESC LIMIT ?)").bind(500).run();
  return apiJson({ ok: true, id });
}

async function getSetting(env: Env, key: string): Promise<string> {
  const row = (await db(env).prepare("SELECT value FROM app_settings WHERE key = ?").bind(key).first()) as { value: string } | null;
  return row?.value || "";
}

async function appLatest(env: Env): Promise<Response> {
  const [version, url, notes, sha256] = await Promise.all([
    getSetting(env, "latest_version"),
    getSetting(env, "latest_url"),
    getSetting(env, "latest_notes"),
    getSetting(env, "latest_sha256"),
  ]);
  return apiJson({ ok: true, version, url, notes, sha256 });
}

async function adminReports(request: Request, env: Env): Promise<Response> {
  if (!(await sessionAccount(env, request, "admin"))) return adminLoginForm();
  const id = Number(new URL(request.url).searchParams.get("id"));
  if (Number.isInteger(id) && id > 0) {
    const r = (await db(env).prepare("SELECT * FROM app_reports WHERE id = ?").bind(id).first()) as Report | null;
    if (!r) return page("Báo lỗi", msg("err", "Không thấy báo lỗi này."), ADMIN_NAV);
    return page(
      `Báo lỗi #${r.id}`,
      `<div class="card"><p><a href="/admin/bao-loi">← Danh sách báo lỗi</a></p><h1>Báo lỗi #${r.id}</h1>
<p class="muted">${esc(dateTimeVN(r.created_at))} · ${esc(r.email || "chưa đăng nhập")} · bản ${esc(r.version || "?")} · máy ${esc(r.installation_id.slice(0, 12))}</p>
${r.note ? `<p><b>Khách ghi:</b> ${esc(r.note)}</p>` : ""}
<pre style="white-space:pre-wrap;font-size:12px;max-height:70vh;overflow:auto;background:#f6f6f6;padding:10px;border-radius:8px">${esc(r.body)}</pre></div>`,
      ADMIN_NAV,
    );
  }
  const rows = ((await db(env).prepare("SELECT id, created_at, installation_id, email, version, note FROM app_reports ORDER BY id DESC LIMIT ?").bind(200).all()).results ||
    []) as Report[];
  const body = rows
    .map(
      (r) => `<tr><td><a href="/admin/bao-loi?id=${r.id}">#${r.id}</a></td><td>${esc(dateTimeVN(r.created_at))}</td><td>${esc(r.email || "—")}<div class="muted">máy ${esc(
        r.installation_id.slice(0, 12),
      )}</div></td><td>${esc(r.version || "")}</td><td>${esc(r.note || "")}</td></tr>`,
    )
    .join("");
  return page(
    "Báo lỗi",
    `<div class="card"><h1>Báo lỗi từ app (${rows.length})</h1><p class="muted">Khách bấm «Gửi báo lỗi» trong app (Cài đặt hoặc Trợ giúp). Nhật ký đã được xoá token trước khi gửi.</p>
<table><thead><tr><th>#</th><th>Lúc</th><th>Khách</th><th>Bản</th><th>Ghi chú</th></tr></thead><tbody>${
      body || `<tr><td colspan="5" class="muted">Chưa có báo lỗi nào.</td></tr>`
    }</tbody></table></div>`,
    ADMIN_NAV,
  );
}

async function adminRelease(request: Request, env: Env): Promise<Response> {
  if (!(await sessionAccount(env, request, "admin"))) return adminLoginForm();
  let notice = "";
  let error = "";
  if (request.method === "POST") {
    const data = await form(request);
    const version = clean(data.get("version"), 40);
    const url = clean(data.get("url"), 500);
    const notes = clean(data.get("notes"), 500);
    const sha256 = clean(data.get("sha256"), 80).toLowerCase();
    if (version && !VERSION_RE.test(version)) error = "Phiên bản chỉ gồm chữ, số và . + - _ (vd 3.0.1+9e22b6b).";
    else if (url && !/^https:\/\/[^\s"'<>]+$/.test(url)) error = "Link tải phải bắt đầu bằng https://";
    else if (sha256 && !/^[0-9a-f]{64}$/.test(sha256)) error = "SHA-256 phải là 64 ký tự 0-9, a-f (Claude gửi kèm mỗi bản cài).";
    else {
      for (const [k, v] of [
        ["latest_version", version],
        ["latest_url", url],
        ["latest_notes", notes],
        ["latest_sha256", sha256],
      ]) {
        await db(env).prepare("INSERT INTO app_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value").bind(k, v).run();
      }
      notice = version ? `Đã báo bản ${version} cho mọi app.` : "Đã tắt thông báo bản mới.";
    }
  }
  const [version, url, notes, sha256] = await Promise.all([
    getSetting(env, "latest_version"),
    getSetting(env, "latest_url"),
    getSetting(env, "latest_notes"),
    getSetting(env, "latest_sha256"),
  ]);
  return page(
    "Bản mới",
    `${msg("ok", notice)}${msg("err", error)}<div class="card"><h1>Thông báo bản mới cho app</h1>
<p class="muted">App của khách kiểm tra vài giờ một lần. Có bản mới hơn thì app tự tải bộ cài về, kiểm tra mã SHA-256 rồi mời khách bấm «Cập nhật ngay» (app tự cài và mở lại). Thiếu SHA-256 thì app chỉ hiện nút tải tay. Để trống phiên bản để tắt.</p>
<form method="post" action="/admin/ban-moi">
<label>Phiên bản mới nhất<input name="version" value="${esc(version)}" placeholder="3.0.1+9e22b6b"></label>
<label>Link tải bộ cài (https, vd Google Drive)<input name="url" value="${esc(url)}" placeholder="https://..."></label>
<label>SHA-256 của file .exe (để app tự cập nhật an toàn)<input name="sha256" value="${esc(sha256)}" placeholder="64 ký tự, Claude gửi kèm mỗi bản cài" spellcheck="false"></label>
<label>Ghi chú ngắn cho khách<input name="notes" value="${esc(notes)}" placeholder="Sửa lỗi up ảnh, mở app nhanh hơn"></label>
<button>Lưu</button></form></div>`,
    ADMIN_NAV,
  );
}

interface Report {
  id: number;
  created_at: number;
  installation_id: string;
  email: string;
  version: string;
  note: string;
  body: string;
}

function dateTimeVN(ts: number): string {
  const d = new Date((ts + 7 * 3600) * 1000);
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(d.getUTCHours())}:${p(d.getUTCMinutes())} ${p(d.getUTCDate())}/${p(d.getUTCMonth() + 1)}/${d.getUTCFullYear()}`;
}

// ---------- router ----------

const WEB = new Set([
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
  "/admin/ban-moi",
]);
const API = new Set(["/account/app-login", "/account/app-refresh", "/app/report", "/app/latest"]);

/** Trả Response nếu đường dẫn thuộc phần tài khoản, null nếu không. */
export async function handleAccounts(request: Request, env: Env, path: string): Promise<Response | null> {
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
  if (isPost && !sameOrigin(request)) return page("Lỗi", msg("err", "Yêu cầu không hợp lệ. Mở lại trang rồi thử lại."));
  switch (path) {
    case "/":
      return home(env, !!(await sessionAccount(env, request, "user")));
    case "/dang-ky":
      if (isPost) return register(request, env);
      return (await sessionAccount(env, request, "user")) ? redirect("/tai-khoan") : registerForm();
    case "/dang-nhap":
      if (isPost) return login(request, env);
      return (await sessionAccount(env, request, "user")) ? redirect("/tai-khoan") : loginForm();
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
