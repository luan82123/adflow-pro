import { env, SELF } from "cloudflare:test";
import { beforeEach, describe, expect, it } from "vitest";
import { b64uDecode } from "../src/codec";
import type { D1Like, Env } from "../src/env";
import { verifyLicense } from "../src/license";
import { resetMemoryLimits } from "../src/ratelimit";
import schema from "../schema.sql?raw";

const bindings = env as unknown as Env & { LICENSE_DB: D1Like };
const IID_A = "a".repeat(32);
const IID_B = "b".repeat(32);

async function post(body: unknown, ip = "1.1.1.1") {
  return SELF.fetch("https://broker.test/license/activate", {
    method: "POST",
    headers: { "content-type": "application/json", "cf-connecting-ip": ip },
    body: JSON.stringify(body),
  });
}

beforeEach(async () => {
  resetMemoryLimits();
  for (const stmt of schema.split(";").map((s: string) => s.replace(/--.*$/gm, "").trim()).filter(Boolean) as string[]) {
    await bindings.LICENSE_DB.prepare(stmt).bind().run();
  }
  await bindings.LICENSE_DB.prepare("DELETE FROM license_keys").bind().run();
  await bindings.LICENSE_DB.prepare(
    "INSERT INTO license_keys (key, tier, days, customer) VALUES ('ADFLOW-ABCD-EFGH-JKLM','pro',30,'Khach A'), ('ADFLOW-2345-6789-WXYZ','basic',7,NULL)",
  ).bind().run();
  await bindings.LICENSE_DB.prepare("INSERT INTO license_keys (key, tier, days, revoked) VALUES ('ADFLOW-RRRR-RRRR-RRRR','pro',30,1)").bind().run();
});

describe("/license/activate", () => {
  it("binds the key to the first machine and returns a license the app/broker accept", async () => {
    const res = await post({ key: "adflow-abcd-efgh-jklm", installation_id: IID_A, email: "khach@example.com" });
    expect(res.status).toBe(200);
    const data = (await res.json()) as { ok: boolean; license: string; tier: string; exp: number };
    expect(data.ok).toBe(true);
    expect(data.tier).toBe("pro");
    const verdict = await verifyLicense(data.license, bindings.LICENSE_PUBLIC_KEY, IID_A, "[]");
    expect(verdict.ok).toBe(true);
    const payload = JSON.parse(new TextDecoder().decode(b64uDecode(data.license.split(".")[1])));
    expect(payload.installation_id).toBe(IID_A);
    expect(payload.customer).toBe("Khach A");
    expect(payload.max_ad_accounts).toBe(0);
    const days = (payload.exp - Math.floor(Date.now() / 1000)) / 86400;
    expect(days).toBeGreaterThan(29.9);
    expect(days).toBeLessThanOrEqual(30);
  });

  it("same machine can activate again (reinstall) with the same expiry; another machine is refused", async () => {
    const first = (await (await post({ key: "ADFLOW-ABCD-EFGH-JKLM", installation_id: IID_A, email: "khach@example.com" })).json()) as { exp: number };
    const again = await post({ key: "ADFLOW-ABCD-EFGH-JKLM", installation_id: IID_A, email: "khach@example.com" });
    expect(again.status).toBe(200);
    expect(((await again.json()) as { exp: number }).exp).toBe(first.exp);
    const other = await post({ key: "ADFLOW-ABCD-EFGH-JKLM", installation_id: IID_B, email: "khach@example.com" });
    expect(other.status).toBe(409);
    expect(await other.json()).toEqual({ ok: false, error: "key_used" });
  });

  it("basic tier keeps the 5-account cap", async () => {
    const data = (await (await post({ key: "ADFLOW-2345-6789-WXYZ", installation_id: IID_B, email: "khach@example.com" })).json()) as { license: string };
    const payload = JSON.parse(new TextDecoder().decode(b64uDecode(data.license.split(".")[1])));
    expect(payload.tier).toBe("basic");
    expect(payload.max_ad_accounts).toBe(5);
  });

  it("rejects unknown, revoked, malformed keys and bad machine ids", async () => {
    expect((await post({ key: "ADFLOW-ZZZZ-ZZZZ-ZZZZ", installation_id: IID_A, email: "khach@example.com" })).status).toBe(404);
    expect((await post({ key: "ADFLOW-RRRR-RRRR-RRRR", installation_id: IID_A, email: "khach@example.com" })).status).toBe(403);
    expect((await post({ key: "hello", installation_id: IID_A, email: "khach@example.com" })).status).toBe(400);
    expect((await post({ key: "ADFLOW-ABCD-EFGH-JKLM", installation_id: "../x", email: "khach@example.com" })).status).toBe(400);
    const row = await bindings.LICENSE_DB.prepare("SELECT installation_id FROM license_keys WHERE key='ADFLOW-ABCD-EFGH-JKLM'").bind().first();
    expect(row).toEqual({ installation_id: null });
  });

  it("expired activation is refused", async () => {
    await bindings.LICENSE_DB.prepare(
      "UPDATE license_keys SET installation_id=?, activated_at=1, exp=2 WHERE key='ADFLOW-ABCD-EFGH-JKLM'",
    ).bind(IID_A).run();
    const res = await post({ key: "ADFLOW-ABCD-EFGH-JKLM", installation_id: IID_A, email: "khach@example.com" });
    expect(res.status).toBe(403);
    expect(await res.json()).toEqual({ ok: false, error: "key_expired" });
  });

  it("rate limits key guessing per IP", async () => {
    let last = 0;
    for (let i = 0; i < 11; i++) last = (await post({ key: "ADFLOW-ZZZZ-ZZZZ-ZZZ" + "A", installation_id: IID_A, email: "khach@example.com" }, "9.9.9.9")).status;
    expect(last).toBe(429);
  });

  it("requires a valid email and stores it with the key", async () => {
    const bad = await post({ key: "ADFLOW-ABCD-EFGH-JKLM", installation_id: IID_A, email: "khong-phai-email" });
    expect(bad.status).toBe(400);
    expect(await bad.json()).toEqual({ ok: false, error: "email_invalid" });
    const none = await post({ key: "ADFLOW-ABCD-EFGH-JKLM", installation_id: IID_A });
    expect(none.status).toBe(400);
    let row = await bindings.LICENSE_DB.prepare("SELECT installation_id, email FROM license_keys WHERE key='ADFLOW-2345-6789-WXYZ'").bind().first();
    expect(row).toEqual({ installation_id: null, email: null });
    const ok = await post({ key: "ADFLOW-2345-6789-WXYZ", installation_id: IID_A, email: "  Anh.Ba@Gmail.com " });
    expect(ok.status).toBe(200);
    const data = (await ok.json()) as { license: string; customer: string };
    expect(data.customer).toBe("anh.ba@gmail.com");
    row = await bindings.LICENSE_DB.prepare("SELECT installation_id, email FROM license_keys WHERE key='ADFLOW-2345-6789-WXYZ'").bind().first();
    expect(row).toEqual({ installation_id: IID_A, email: "anh.ba@gmail.com" });
    // Kích hoạt lại cùng máy với email khác không ghi đè email đã lưu.
    await post({ key: "ADFLOW-2345-6789-WXYZ", installation_id: IID_A, email: "khac@example.com" });
    row = await bindings.LICENSE_DB.prepare("SELECT email FROM license_keys WHERE key='ADFLOW-2345-6789-WXYZ'").bind().first();
    expect(row).toEqual({ email: "anh.ba@gmail.com" });
  });

  it("only POST", async () => {
    const res = await SELF.fetch("https://broker.test/license/activate");
    expect(res.status).toBe(405);
  });
});
