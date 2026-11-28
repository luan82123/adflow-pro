import { env } from "cloudflare:test";
import { beforeEach, describe, expect, it } from "vitest";
import { hashPassword } from "../src/accounts";
import type { D1Like, Env } from "../src/env";
import { verifyLicense } from "../src/license";
import { resetMemoryLimits } from "../src/ratelimit";
import { handleV2 } from "../src/v2";
import schema from "../schema.sql?raw";

// D1 trong test là DB tạm của miniflare (bộ nhớ), không phải D1 thật.
const bindings = env as unknown as Env & { LICENSE_DB: D1Like };
const BASE = "https://adflow-account-v2.test";
const IID_A = "a".repeat(32);
const IID_B = "b".repeat(32);

async function call(path: string, body: unknown, method = "POST") {
  const res = await handleV2(
    new Request(BASE + path, {
      method,
      headers: { "content-type": "application/json", "cf-connecting-ip": "4.4.4.4" },
      body: method === "POST" ? JSON.stringify(body) : undefined,
    }),
    bindings,
  );
  return { status: res.status, body: (await res.json()) as Record<string, any> };
}

const reg = (email = "moi@example.com", iid = IID_A, password = "MatKhau#2026") =>
  call("/v2/app/register", { email, password, again: password, name: "Khach Moi", phone: "0911", installation_id: iid, device_label: "Windows PC" });

async function sql(text: string, ...values: unknown[]) {
  await bindings.LICENSE_DB.prepare(text).bind(...values).run();
}

async function grant(email: string, tier = "pro", exp = 0) {
  await sql("UPDATE accounts SET tier = ?, exp = ? WHERE email = ?", tier, exp, email);
}

beforeEach(async () => {
  resetMemoryLimits();
  for (const stmt of schema.split(";").map((s: string) => s.replace(/--.*$/gm, "").trim()).filter(Boolean) as string[]) {
    await sql(stmt);
  }
  for (const table of ["accounts", "account_devices", "web_sessions", "admins"]) {
    await sql(["DELETE", "FROM", table].join(" "));
  }
  await sql("INSERT INTO admins (email, pass_hash) VALUES (?, ?)", "boss@example.com", await hashPassword("QuanTri#2026"));
});

describe("v2 app account api", () => {
  it("register in app: pending, refresh, no license; duplicate email blocked", async () => {
    const r = await reg();
    expect(r.status).toBe(200);
    expect(r.body.status).toBe("no_plan");
    expect(r.body.refresh.length).toBeGreaterThan(20);
    expect(r.body.license).toBeUndefined();
    expect(r.body.contact).toContain("Zalo");
    const again = await reg();
    expect(again.status).toBe(409);
    expect(again.body.error).toBe("email_taken");
  });

  it("weak password and bad email rejected", async () => {
    expect((await reg("sai-email")).body.error).toBe("email_invalid");
    const weak = await reg("a@example.com", IID_A, "123");
    expect(weak.status).toBe(400);
    expect(weak.body.error).toBe("password_weak");
    expect(weak.body.message).toBeTruthy();
  });

  it("admin grants plan to email: refresh returns license for this machine and tier", async () => {
    const r = await reg();
    await grant("moi@example.com", "agency");
    const f = await call("/v2/app/refresh", { installation_id: IID_A, refresh: r.body.refresh });
    expect(f.body.status).toBe("active");
    expect(f.body.tier).toBe("agency");
    expect((await verifyLicense(f.body.license, bindings.LICENSE_PUBLIC_KEY, IID_A, "[]")).ok).toBe(true);
    expect((await verifyLicense(f.body.license, bindings.LICENSE_PUBLIC_KEY, IID_B, "[]")).ok).toBe(false);
  });

  it("login: wrong password 401, ok returns status, device limit 409, disabled 403", async () => {
    await reg();
    expect((await call("/v2/app/login", { email: "moi@example.com", password: "sai", installation_id: IID_A })).status).toBe(401);
    const ok = await call("/v2/app/login", { email: "MOI@example.com ", password: "MatKhau#2026", installation_id: IID_A });
    expect(ok.status).toBe(200);
    expect(ok.body.status).toBe("no_plan");
    const other = await call("/v2/app/login", { email: "moi@example.com", password: "MatKhau#2026", installation_id: IID_B });
    expect(other.status).toBe(409);
    expect(other.body.error).toBe("device_limit");
    await sql("UPDATE accounts SET disabled = 1");
    expect((await call("/v2/app/login", { email: "moi@example.com", password: "MatKhau#2026", installation_id: IID_A })).status).toBe(403);
  });

  it("expired plan: no license; removed device: device_removed", async () => {
    const r = await reg();
    await grant("moi@example.com", "pro", Math.floor(Date.now() / 1000) - 10);
    const f = await call("/v2/app/refresh", { installation_id: IID_A, refresh: r.body.refresh });
    expect(f.body.status).toBe("expired");
    expect(f.body.license).toBeUndefined();
    await sql(["DELETE", "FROM", "account_devices"].join(" "));
    const gone = await call("/v2/app/refresh", { installation_id: IID_A, refresh: r.body.refresh });
    expect(gone.status).toBe(401);
    expect(gone.body.error).toBe("device_removed");
  });

  it("v2 server has no v1 license routes and no tiktok", async () => {
    expect((await call("/account/app-login", {})).status).toBe(404);
    expect((await call("/oauth/start", {})).status).toBe(404);
    expect((await call("/activate", {})).status).toBe(404);
    expect((await call("/healthz", null, "GET")).body.service).toBe("adflow-account-v3");
    const admin = await handleV2(new Request(BASE + "/admin"), bindings);
    expect(await admin.text()).toContain("Đăng nhập");
  });
});

describe("v2 admin setup", () => {
  const setupEnv = () => ({ ...bindings, ADMIN_SETUP_CODE: "ma-khoi-tao-2026-xyz" }) as Env;
  const post = (fields: Record<string, string>, e: Env) =>
    handleV2(
      new Request(BASE + "/admin/khoi-tao", {
        method: "POST",
        headers: { "content-type": "application/x-www-form-urlencoded", origin: BASE, "cf-connecting-ip": "5.5.5.5" },
        body: new URLSearchParams(fields).toString(),
      }),
      e,
    );

  it("only works with the right code while no admin exists", async () => {
    await sql(["DELETE", "FROM", "admins"].join(" "));
    const e = setupEnv();
    const page = await handleV2(new Request(BASE + "/admin/khoi-tao"), e);
    expect(await page.text()).toContain("Tạo tài khoản quản trị");
    const wrong = await post({ code: "sai", email: "chu@example.com", password: "QuanTri#2026", again: "QuanTri#2026" }, e);
    expect(await wrong.text()).toContain("không đúng");
    const ok = await post({ code: "ma-khoi-tao-2026-xyz", email: "chu@example.com", password: "QuanTri#2026", again: "QuanTri#2026" }, e);
    expect(ok.status).toBe(303);
    const again = await handleV2(new Request(BASE + "/admin/khoi-tao"), e);
    expect(again.status).toBe(303);
    const noCode = await handleV2(new Request(BASE + "/admin/khoi-tao"), bindings);
    expect(noCode.status).toBe(303);
  });
});

describe("v2 admin setup code from d1", () => {
  it("code stored in app_settings works once and is removed", async () => {
    await sql(["DELETE", "FROM", "admins"].join(" "));
    await sql("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('admin_setup_code', 'ma-trong-d1-123456')");
    const res = await handleV2(
      new Request(BASE + "/admin/khoi-tao", {
        method: "POST",
        headers: { "content-type": "application/x-www-form-urlencoded", origin: BASE, "cf-connecting-ip": "6.6.6.6" },
        body: new URLSearchParams({ code: "ma-trong-d1-123456", email: "chu@example.com", password: "QuanTri#2026", again: "QuanTri#2026" }).toString(),
      }),
      bindings,
    );
    expect(res.status).toBe(303);
    const left = await bindings.LICENSE_DB.prepare("SELECT COUNT(*) AS n FROM app_settings WHERE key = 'admin_setup_code'").bind().first();
    expect((left as { n: number }).n).toBe(0);
  });
});
