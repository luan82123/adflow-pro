import { env, SELF } from "cloudflare:test";
import { beforeEach, describe, expect, it } from "vitest";
import { b64uDecode } from "../src/codec";
import { hashPassword, LICENSE_WINDOW } from "../src/accounts";
import type { D1Like, Env } from "../src/env";
import { verifyLicense } from "../src/license";
import { resetMemoryLimits } from "../src/ratelimit";
import schema from "../schema.sql?raw";

const bindings = env as unknown as Env & { LICENSE_DB: D1Like };
const BASE = "https://broker.test";
const IID_A = "a".repeat(32);
const IID_B = "b".repeat(32);

function cookieFrom(res: Response): string {
  return (res.headers.get("set-cookie") || "").split(";")[0];
}

async function webPost(path: string, fields: Record<string, string>, cookie = "", origin = BASE) {
  const headers: Record<string, string> = { "content-type": "application/x-www-form-urlencoded", "cf-connecting-ip": "2.2.2.2" };
  if (origin) headers.origin = origin;
  if (cookie) headers.cookie = cookie;
  return SELF.fetch(BASE + path, { method: "POST", headers, body: new URLSearchParams(fields).toString(), redirect: "manual" });
}

async function webGet(path: string, cookie = "") {
  return SELF.fetch(BASE + path, { headers: cookie ? { cookie } : {}, redirect: "manual" });
}

async function api(path: string, body: unknown) {
  return SELF.fetch(BASE + path, {
    method: "POST",
    headers: { "content-type": "application/json", "cf-connecting-ip": "3.3.3.3" },
    body: JSON.stringify(body),
  });
}

async function registerCustomer(email = "khach@example.com", password = "MatKhau#2026") {
  return webPost("/dang-ky", { email, name: "Khách A", phone: "0900000000", password, again: password });
}

async function adminCookie(): Promise<string> {
  const res = await webPost("/admin/dang-nhap", { email: "boss@example.com", password: "QuanTri#2026" });
  expect(res.status).toBe(303);
  return cookieFrom(res);
}

async function accountId(email: string): Promise<number> {
  const row = (await bindings.LICENSE_DB.prepare("SELECT id FROM accounts WHERE email = ?").bind(email).first()) as { id: number };
  return row.id;
}

beforeEach(async () => {
  resetMemoryLimits();
  for (const stmt of schema.split(";").map((s: string) => s.replace(/--.*$/gm, "").trim()).filter(Boolean) as string[]) {
    await bindings.LICENSE_DB.prepare(stmt).bind().run();
  }
  for (const table of ["accounts", "account_devices", "web_sessions", "admins"]) {
    await bindings.LICENSE_DB.prepare(`DELETE FROM ${table}`).bind().run();
  }
  await bindings.LICENSE_DB.prepare("INSERT INTO admins (email, pass_hash) VALUES (?, ?)").bind("boss@example.com", await hashPassword("QuanTri#2026")).run();
});

describe("đăng ký / đăng nhập web", () => {
  it("khách đăng ký, vào trang tài khoản thấy «Chưa có gói»; email trùng bị chặn", async () => {
    const res = await registerCustomer();
    expect(res.status).toBe(303);
    expect(res.headers.get("location")).toBe("/tai-khoan?moi=1");
    const cookie = cookieFrom(res);
    expect(res.headers.get("set-cookie")).toContain("HttpOnly");
    const page = await (await webGet("/tai-khoan", cookie)).text();
    expect(page).toContain("Chưa có gói");
    expect(page).toContain("khach@example.com");
    const again = await (await registerCustomer()).text();
    expect(again).toContain("đã có tài khoản");
    const row = (await bindings.LICENSE_DB.prepare("SELECT pass_hash FROM accounts").bind().first()) as { pass_hash: string };
    expect(row.pass_hash.startsWith("pbkdf2-sha256$")).toBe(true);
    expect(row.pass_hash).not.toContain("MatKhau");
  });

  it("chặn POST khác nguồn (CSRF) và mật khẩu yếu", async () => {
    const forged = await webPost("/dang-ky", { email: "x@example.com", password: "MatKhau#2026", again: "MatKhau#2026" }, "", "https://evil.test");
    expect(await forged.text()).toContain("Yêu cầu không hợp lệ");
    const weak = await (await webPost("/dang-ky", { email: "y@example.com", password: "123", again: "123" })).text();
    expect(weak).toContain("ít nhất 8 ký tự");
    const count = (await bindings.LICENSE_DB.prepare("SELECT COUNT(*) AS n FROM accounts").bind().first()) as { n: number };
    expect(count.n).toBe(0);
  });

  it("sai mật khẩu không vào được; trang chủ có nút đăng ký", async () => {
    await registerCustomer();
    const bad = await (await webPost("/dang-nhap", { email: "khach@example.com", password: "sai-mat-khau" })).text();
    expect(bad).toContain("không đúng");
    const ok = await webPost("/dang-nhap", { email: "KHACH@example.com", password: "MatKhau#2026" });
    expect(ok.status).toBe(303);
    expect(await (await webGet("/")).text()).toContain("/dang-ky");
  });
});

describe("app đăng nhập bằng tài khoản", () => {
  it("chưa có gói → no_plan; người bán cấp Pro 30 ngày → app nhận license gắn máy, làm mới được", async () => {
    await registerCustomer();
    const noPlan = await api("/account/app-login", { email: "khach@example.com", password: "MatKhau#2026", installation_id: IID_A });
    expect(noPlan.status).toBe(403);
    expect(((await noPlan.json()) as { error: string }).error).toBe("no_plan");

    const admin = await adminCookie();
    const id = await accountId("khach@example.com");
    const saved = await webPost("/admin/tai-khoan", { id: String(id), tier: "pro", days: "30", max_devices: "1", action: "save" }, admin);
    expect(await saved.text()).toContain("Đã lưu");

    const res = await api("/account/app-login", { email: "khach@example.com", password: "MatKhau#2026", installation_id: IID_A, device_label: "PC văn phòng" });
    expect(res.status).toBe(200);
    const data = (await res.json()) as { ok: boolean; license: string; exp: number; tier: string; refresh: string; plan_exp: number };
    expect(data.tier).toBe("pro");
    expect((await verifyLicense(data.license, bindings.LICENSE_PUBLIC_KEY, IID_A, "[]")).ok).toBe(true);
    expect((await verifyLicense(data.license, bindings.LICENSE_PUBLIC_KEY, IID_B, "[]")).ok).toBe(false);
    const now = Math.floor(Date.now() / 1000);
    expect(data.exp).toBeLessThanOrEqual(now + LICENSE_WINDOW + 2);
    expect(data.plan_exp).toBeGreaterThan(now + 29 * 86400);
    const payload = JSON.parse(new TextDecoder().decode(b64uDecode(data.license.split(".")[1])));
    expect(payload.note).toBe(`acct:${id}`);

    const refreshed = await api("/account/app-refresh", { installation_id: IID_A, refresh: data.refresh });
    expect(refreshed.status).toBe(200);
    expect(((await refreshed.json()) as { ok: boolean }).ok).toBe(true);
    const wrong = await api("/account/app-refresh", { installation_id: IID_A, refresh: "x".repeat(43) });
    expect(wrong.status).toBe(401);
  });

  it("giới hạn số máy; khách gỡ máy cũ trên web thì máy mới đăng nhập được, máy cũ không làm mới được nữa", async () => {
    const reg = await registerCustomer();
    const cookie = cookieFrom(reg);
    const admin = await adminCookie();
    const id = await accountId("khach@example.com");
    await webPost("/admin/tai-khoan", { id: String(id), tier: "agency", days: "90", max_devices: "1", action: "save" }, admin);
    const first = (await (await api("/account/app-login", { email: "khach@example.com", password: "MatKhau#2026", installation_id: IID_A })).json()) as { refresh: string };
    const blocked = await api("/account/app-login", { email: "khach@example.com", password: "MatKhau#2026", installation_id: IID_B });
    expect(blocked.status).toBe(409);
    expect(((await blocked.json()) as { error: string }).error).toBe("device_limit");
    const removed = await webPost("/tai-khoan/go-may", { iid: IID_A }, cookie);
    expect(await removed.text()).toContain("Đã gỡ máy");
    const second = await api("/account/app-login", { email: "khach@example.com", password: "MatKhau#2026", installation_id: IID_B });
    expect(second.status).toBe(200);
    const old = await api("/account/app-refresh", { installation_id: IID_A, refresh: first.refresh });
    expect(((await old.json()) as { error: string }).error).toBe("device_removed");
  });

  it("hết hạn hoặc bị khoá thì không làm mới được; gia hạn cộng từ hạn cũ", async () => {
    await registerCustomer();
    const admin = await adminCookie();
    const id = await accountId("khach@example.com");
    await webPost("/admin/tai-khoan", { id: String(id), tier: "pro", days: "30", max_devices: "2", action: "save" }, admin);
    const login = (await (await api("/account/app-login", { email: "khach@example.com", password: "MatKhau#2026", installation_id: IID_A })).json()) as { refresh: string };
    const before = (await bindings.LICENSE_DB.prepare("SELECT exp FROM accounts WHERE id = ?").bind(id).first()) as { exp: number };
    await webPost("/admin/tai-khoan", { id: String(id), tier: "pro", days: "30", max_devices: "2", action: "save" }, admin);
    const after = (await bindings.LICENSE_DB.prepare("SELECT exp FROM accounts WHERE id = ?").bind(id).first()) as { exp: number };
    expect(after.exp - before.exp).toBe(30 * 86400);

    await webPost("/admin/tai-khoan", { id: String(id), action: "disable" }, admin);
    const locked = await api("/account/app-refresh", { installation_id: IID_A, refresh: login.refresh });
    expect(((await locked.json()) as { error: string }).error).toBe("disabled");
    await webPost("/admin/tai-khoan", { id: String(id), action: "enable" }, admin);
    await bindings.LICENSE_DB.prepare("UPDATE accounts SET exp = ? WHERE id = ?").bind(Math.floor(Date.now() / 1000) - 10, id).run();
    const expired = await api("/account/app-refresh", { installation_id: IID_A, refresh: login.refresh });
    expect(((await expired.json()) as { error: string }).error).toBe("expired");
  });

  it("trang quản trị cần đăng nhập; đặt lại mật khẩu tạo mật khẩu tạm dùng được", async () => {
    await registerCustomer();
    const anon = await (await webGet("/admin")).text();
    expect(anon).toContain("Quản trị AdFlow");
    expect(anon).not.toContain("khach@example.com");
    const admin = await adminCookie();
    expect(await (await webGet("/admin", admin)).text()).toContain("khach@example.com");
    const id = await accountId("khach@example.com");
    const reset = await (await webPost("/admin/tai-khoan", { id: String(id), action: "reset_password" }, admin)).text();
    const temp = /Mật khẩu mới của khach@example\.com: ([A-Za-z0-9]+)/.exec(reset)?.[1] || "";
    expect(temp.length).toBeGreaterThan(8);
    const ok = await webPost("/dang-nhap", { email: "khach@example.com", password: temp });
    expect(ok.status).toBe(303);
  });

  it("app gửi báo lỗi; admin xem được; khách vãng lai không xem được", async () => {
    const sent = await api("/app/report", { installation_id: IID_A, version: "1.0.0-rc+abc1234", email: "Khach@Example.com", note: "Pixel không hiện", log: "dòng log <script>x</script>" });
    expect(sent.status).toBe(200);
    const { id } = (await sent.json()) as { id: number };
    expect(id).toBeGreaterThan(0);
    expect((await api("/app/report", { installation_id: "xyz", log: "a" })).status).toBe(400);
    expect(await (await webGet(`/admin/bao-loi?id=${id}`)).text()).not.toContain("Pixel không hiện");
    const admin = await adminCookie();
    const list = await (await webGet("/admin/bao-loi", admin)).text();
    expect(list).toContain("khach@example.com");
    const one = await (await webGet(`/admin/bao-loi?id=${id}`, admin)).text();
    expect(one).toContain("Pixel không hiện");
    expect(one).toContain("&lt;script&gt;");
    expect(one).not.toContain("<script>x");
  });

  it("admin đặt bản mới; app đọc /app/latest", async () => {
    const empty = (await (await SELF.fetch(BASE + "/app/latest")).json()) as { version: string };
    expect(empty.version).toBe("");
    const admin = await adminCookie();
    const bad = await (await webPost("/admin/ban-moi", { version: "1.0.0", url: "http://x.test/a.zip", notes: "" }, admin)).text();
    expect(bad).toContain("https://");
    await webPost("/admin/ban-moi", { version: "1.0.0-rc+9e22b6b", url: "https://drive.example.com/a.zip", notes: "Sửa lỗi ảnh" }, admin);
    const latest = (await (await SELF.fetch(BASE + "/app/latest")).json()) as { version: string; url: string; notes: string };
    expect(latest).toMatchObject({ version: "1.0.0-rc+9e22b6b", url: "https://drive.example.com/a.zip", notes: "Sửa lỗi ảnh" });
    const anon = await webPost("/admin/ban-moi", { version: "9.9.9", url: "https://evil.test/x" });
    expect(await anon.text()).toContain("Quản trị AdFlow");
    expect(((await (await SELF.fetch(BASE + "/app/latest")).json()) as { version: string }).version).toBe("1.0.0-rc+9e22b6b");
    const badSha = await (await webPost("/admin/ban-moi", { version: "3.0.1", url: "https://d.test/a.exe", sha256: "abc" }, admin)).text();
    expect(badSha).toContain("SHA-256");
    const sha = "a".repeat(64);
    await webPost("/admin/ban-moi", { version: "3.0.1+abc1234", url: "https://d.test/a.exe", sha256: sha.toUpperCase(), notes: "" }, admin);
    const withSha = (await (await SELF.fetch(BASE + "/app/latest")).json()) as { sha256: string };
    expect(withSha.sha256).toBe(sha);
  });
});
