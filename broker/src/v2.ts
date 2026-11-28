import { sha256Hex } from "./codec";
import type { Env } from "./env";
import {
  type Account,
  accountByEmail,
  accountById,
  apiJson,
  clean,
  contactOf,
  db,
  devicesOf,
  esc,
  form,
  msg,
  page,
  redirect,
  sameOrigin,
  handleAccounts,
  hashPassword,
  IID_RE,
  ip,
  issue,
  limited,
  normalizeEmail,
  now,
  passwordProblem,
  planState,
  randomToken,
  readBody,
  verifyPassword,
} from "./accounts";

/**
 * Máy chủ tài khoản AdFlow Pro (V2 đã chốt chạy bản cũ ở adflow-account-v2; V3 chạy ở adflow-account-v3, D1 riêng).
 * Khách đăng ký và đăng nhập ngay trong app bằng email. Người bán cấp gói cho email trong /admin.
 * Chưa có gói vẫn đăng nhập được (app hiện màn hình chờ kích hoạt); có gói thì nhận license adflow1.
 * Kết nối TikTok vẫn qua máy chủ V1 (license ký cùng khoá nên máy chủ V1 nhận).
 */

const V2_API = new Set(["/v2/app/register", "/v2/app/login", "/v2/app/refresh"]);

async function bindDevice(env: Env, acc: Account, iid: string, label: string | null): Promise<string | Response> {
  const devices = await devicesOf(env, acc.id);
  const known = devices.find((d) => d.installation_id === iid);
  if (!known && devices.length >= Math.max(1, acc.max_devices)) {
    return apiJson({ ok: false, error: "device_limit", max_devices: acc.max_devices, contact: contactOf(env) }, 409);
  }
  const refresh = randomToken();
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
  return refresh;
}

/** Trạng thái gói + license (nếu đang có gói). Luôn 200 khi đăng nhập hợp lệ. */
async function statusBody(env: Env, acc: Account, iid: string, refresh?: string): Promise<Response> {
  const state = planState(acc);
  const base: Record<string, unknown> = {
    ok: true,
    status: state,
    email: acc.email,
    name: acc.name || "",
    tier: acc.tier || "",
    plan_exp: acc.exp || 0,
    contact: contactOf(env),
  };
  if (refresh) base.refresh = refresh;
  if (state === "active") {
    const issued = await issue(env, acc, iid);
    if (!issued) return apiJson({ ok: false, error: "not_configured" }, 503);
    base.license = issued.license;
    base.exp = issued.exp;
  }
  return apiJson(base);
}

async function v2Register(request: Request, env: Env): Promise<Response> {
  const body = await readBody(request);
  if (!body) return apiJson({ ok: false, error: "bad_request" }, 400);
  const iid = String(body.installation_id || "");
  if (!IID_RE.test(iid)) return apiJson({ ok: false, error: "bad_request" }, 400);
  if (await limited(env, "v2register", ip(request), 5)) return apiJson({ ok: false, error: "rate_limited" }, 429);
  const email = normalizeEmail(body.email);
  if (!email) return apiJson({ ok: false, error: "email_invalid" }, 400);
  const password = String(body.password || "");
  const problem = passwordProblem(password, String(body.again ?? password), email);
  if (problem) return apiJson({ ok: false, error: "password_weak", message: problem }, 400);
  if (await accountByEmail(env, email)) return apiJson({ ok: false, error: "email_taken" }, 409);
  const name = clean(body.name, 100) || null;
  const phone = clean(body.phone, 30) || null;
  await db(env)
    .prepare("INSERT INTO accounts (email, pass_hash, name, phone, max_devices, disabled, created_at) VALUES (?, ?, ?, ?, 1, 0, ?)")
    .bind(email, await hashPassword(password), name, phone, now())
    .run();
  const acc = await accountByEmail(env, email);
  if (!acc) return apiJson({ ok: false, error: "server_error" }, 500);
  const bound = await bindDevice(env, acc, iid, clean(body.device_label, 80) || null);
  if (bound instanceof Response) return bound;
  return statusBody(env, acc, iid, bound);
}

async function v2Login(request: Request, env: Env): Promise<Response> {
  const body = await readBody(request);
  if (!body) return apiJson({ ok: false, error: "bad_request" }, 400);
  const iid = String(body.installation_id || "");
  if (!IID_RE.test(iid)) return apiJson({ ok: false, error: "bad_request" }, 400);
  if (await limited(env, "v2login", ip(request))) return apiJson({ ok: false, error: "rate_limited" }, 429);
  const email = normalizeEmail(body.email);
  const acc = email ? await accountByEmail(env, email) : null;
  if (!acc || !(await verifyPassword(String(body.password || ""), acc.pass_hash))) return apiJson({ ok: false, error: "bad_credentials" }, 401);
  if (acc.disabled) return apiJson({ ok: false, error: "disabled", contact: contactOf(env) }, 403);
  const bound = await bindDevice(env, acc, iid, clean(body.device_label, 80) || null);
  if (bound instanceof Response) return bound;
  return statusBody(env, acc, iid, bound);
}

async function v2Refresh(request: Request, env: Env): Promise<Response> {
  const body = await readBody(request);
  if (!body) return apiJson({ ok: false, error: "bad_request" }, 400);
  const iid = String(body.installation_id || "");
  const refresh = String(body.refresh || "");
  if (!IID_RE.test(iid) || refresh.length < 20 || refresh.length > 100) return apiJson({ ok: false, error: "bad_request" }, 400);
  if (await limited(env, "v2refresh", iid, 30)) return apiJson({ ok: false, error: "rate_limited" }, 429);
  const device = (await db(env)
    .prepare("SELECT account_id FROM account_devices WHERE installation_id = ? AND refresh_hash = ?")
    .bind(iid, await sha256Hex(refresh))
    .first()) as { account_id: number } | null;
  const acc = device ? await accountById(env, device.account_id) : null;
  if (!acc) return apiJson({ ok: false, error: "device_removed" }, 401);
  await db(env).prepare("UPDATE account_devices SET last_seen = ? WHERE account_id = ? AND installation_id = ?").bind(now(), acc.id, iid).run();
  return statusBody(env, acc, iid);
}

/** Tạo quản trị đầu tiên: chỉ khi bảng admins trống và nhập đúng ADMIN_SETUP_CODE (secret người bán tự đặt). */
async function adminSetup(request: Request, env: Env): Promise<Response> {
  // Mã một lần: biến ADMIN_SETUP_CODE hoặc dòng app_settings 'admin_setup_code' (người bán đặt trong D1). Dùng xong bị xoá.
  const stored = (await db(env).prepare("SELECT value FROM app_settings WHERE key = 'admin_setup_code'").bind().first()) as { value: string } | null;
  const code = ((env.ADMIN_SETUP_CODE || "").trim() || String(stored?.value || "").trim());
  const count = (await db(env).prepare("SELECT COUNT(*) AS n FROM admins").bind().first()) as { n: number } | null;
  if (Number(count?.n || 0) > 0 || code.length < 12) return redirect("/admin");
  const view = (error = "", email = "") =>
    page(
      "Tạo quản trị",
      `<div class="card narrow"><h1>Tạo tài khoản quản trị</h1><p class="sub">Chỉ làm một lần. Mã chỉ dùng được một lần.</p>${msg("err", error)}
<form method="post" action="/admin/khoi-tao"><label for="code">Mã khởi tạo (ADMIN_SETUP_CODE)</label><input id="code" name="code" type="password" required>
<label for="email">Email quản trị</label><input id="email" name="email" type="email" required value="${esc(email)}">
<label for="password">Mật khẩu (ít nhất 8 ký tự)</label><input id="password" name="password" type="password" required minlength="8" autocomplete="new-password">
<label for="again">Nhập lại mật khẩu</label><input id="again" name="again" type="password" required minlength="8" autocomplete="new-password">
<p style="margin-top:18px"><button>Tạo quản trị</button></p></form></div>`,
    );
  if (request.method !== "POST") return view();
  if (!sameOrigin(request)) return view("Yêu cầu không hợp lệ. Mở lại trang rồi thử lại.");
  if (await limited(env, "adminsetup", ip(request), 5)) return view("Thử lại sau 1 phút.");
  const data = await form(request);
  const email = normalizeEmail(data.get("email"));
  const given = String(data.get("code") || "");
  const a = new TextEncoder().encode(given);
  const b = new TextEncoder().encode(code);
  let diff = a.length ^ b.length;
  for (let i = 0; i < Math.min(a.length, b.length); i++) diff |= a[i] ^ b[i];
  if (diff !== 0) return view("Mã khởi tạo không đúng.", email);
  if (!email) return view("Email không hợp lệ.", email);
  const password = String(data.get("password") || "");
  const problem = passwordProblem(password, String(data.get("again") || ""), email);
  if (problem) return view(problem, email);
  await db(env).prepare("INSERT INTO admins (email, pass_hash) VALUES (?, ?)").bind(email, await hashPassword(password)).run();
  await db(env).prepare("DELETE FROM app_settings WHERE key = 'admin_setup_code'").bind().run();
  return redirect("/admin");
}

/** Toàn bộ Worker V2: API app V2 + trang web/admin dùng chung code tài khoản. Không có TikTok, không có key bán sẵn. */
export async function handleV2(request: Request, env: Env): Promise<Response> {
  const path = new URL(request.url).pathname.replace(/\/+$/, "") || "/";
  if (V2_API.has(path)) {
    if (!env.LICENSE_DB) return apiJson({ ok: false, error: "not_configured" }, 503);
    if (request.method !== "POST") return apiJson({ ok: false, error: "method_not_allowed" }, 405);
    if (path === "/v2/app/register") return v2Register(request, env);
    if (path === "/v2/app/login") return v2Login(request, env);
    return v2Refresh(request, env);
  }
  if (path === "/admin/khoi-tao") {
    if (!env.LICENSE_DB) return apiJson({ ok: false, error: "not_configured" }, 503);
    return adminSetup(request, env);
  }
  if (path === "/healthz") return apiJson({ ok: true, service: "adflow-account-v3" });
  // App V2 không dùng đường V1 này; tắt để không lấy license kiểu cũ ở máy chủ V2.
  if (path === "/account/app-login" || path === "/account/app-refresh") return apiJson({ ok: false, error: "not_found" }, 404);
  const handled = await handleAccounts(request, env, path);
  return handled || apiJson({ ok: false, error: "not_found" }, 404);
}

export default {
  fetch(request: Request, env: Env): Promise<Response> {
    return handleV2(request, env);
  },
};
