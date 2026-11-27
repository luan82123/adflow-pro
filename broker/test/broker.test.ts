import { env, fetchMock, SELF } from "cloudflare:test";
import { afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";
import { resetMemoryLimits } from "../src/ratelimit";
import { b64Decode, b64uDecode, b64uEncode, canonical, source } from "../src/codec";
import type { Env } from "../src/env";
import { signLicense } from "../src/license";
import { openSeal, seal } from "../src/seal";
import { issueState } from "../src/state";
import vector from "./vectors/seal-v1.json";

const bindings = env as Env & { LICENSE_PRIVATE_KEY: string };
const TOKEN = "fake-access-token-do-not-log";
const lines: string[] = [];

beforeEach(() => {
  resetMemoryLimits();
});

beforeAll(() => {
  fetchMock.activate();
  fetchMock.disableNetConnect();
  for (const method of ["log", "info", "warn", "error", "debug"] as const) {
    const original = console[method].bind(console);
    console[method] = (...args: unknown[]) => {
      lines.push(args.map((item) => (typeof item === "string" ? item : JSON.stringify(item))).join(" "));
      original(...args);
    };
  }
});

afterEach(() => {
  fetchMock.assertNoPendingInterceptors();
});

async function exePub(): Promise<string> {
  const pair = await crypto.subtle.generateKey({ name: "ECDH", namedCurve: "P-256" }, true, ["deriveBits"]);
  const raw = new Uint8Array(await crypto.subtle.exportKey("raw", pair.publicKey));
  return b64uEncode(raw);
}

async function nonce(): Promise<string> {
  return b64uEncode(crypto.getRandomValues(new Uint8Array(32)));
}

async function licenseFor(iid: string, extra: Record<string, unknown> = {}): Promise<string> {
  return signLicense(
    { exp: 0, features: ["oauth"], installation_id: iid, tier: "basic", v: 1, ...extra },
    b64Decode(bindings.LICENSE_PRIVATE_KEY),
  );
}

async function startBody(iid: string, patch: Record<string, unknown> = {}) {
  return {
    license: await licenseFor(iid),
    installation_id: iid,
    exe_pub: await exePub(),
    port: 8765,
    nonce: await nonce(),
    ...patch,
  };
}

function post(path: string, body: unknown, headers: Record<string, string> = {}): Promise<Response> {
  return SELF.fetch(`https://broker.test${path}`, {
    method: "POST",
    headers: { "content-type": "application/json", ...headers },
    body: JSON.stringify(body),
  });
}

describe("router", () => {
  it("answers healthz and rejects the wrong method and unknown paths", async () => {
    const health = await SELF.fetch("https://broker.test/healthz");
    expect(health.status).toBe(200);
    expect(health.headers.get("cache-control")).toBe("no-store");
    expect(health.headers.get("referrer-policy")).toBe("no-referrer");
    expect(await health.json()).toEqual({ ok: true, version: "1", app_id_configured: true });
    const wrong = await SELF.fetch("https://broker.test/healthz", { method: "POST" });
    expect(wrong.status).toBe(405);
    expect(wrong.headers.get("cache-control")).toBe("no-store");
    const missing = await SELF.fetch("https://broker.test/token/refresh");
    expect(missing.status).toBe(404);
  });
});

describe("license", () => {
  it("returns 403 when the body has no license", async () => {
    const response = await post("/oauth/start", {});
    expect(response.status).toBe(403);
    expect(((await response.json()) as { error: string }).error).toBe("license");
  });

  it("accepts a dev-signed license and does not call TikTok", async () => {
    const iid = "lic-ok";
    const response = await post("/oauth/start", await startBody(iid));
    expect(response.status).toBe(200);
    const payload = (await response.json()) as { authorize_url: string };
    const url = new URL(payload.authorize_url);
    expect(url.origin + url.pathname).toBe("https://tiktok.test/portal/auth");
    expect(url.searchParams.get("app_id")).toBe("test-app-id");
    expect(url.searchParams.get("redirect_uri")).toBe("https://broker.test/oauth/callback");
    expect(url.searchParams.get("state")).toContain(".");
  });

  it("rejects a modified payload, expiry, iid, missing oauth and a revoked license", async () => {
    const modified = await licenseFor("lic-mod");
    const parts = modified.split(".");
    const flipped = parts[1].slice(0, -1) + (parts[1].endsWith("A") ? "B" : "A");
    const cases: Array<Record<string, unknown>> = [
      await startBody("lic-mod", { license: `${parts[0]}.${flipped}.${parts[2]}` }),
      await startBody("lic-exp", { license: await licenseFor("lic-exp", { exp: 1 }) }),
      await startBody("lic-iid", { license: await licenseFor("someone-else") }),
      await startBody("lic-feat", { license: await licenseFor("lic-feat", { tier: "nope", features: ["bulk"] }) }),
      await startBody("revoked-iid", {
        license: await signLicense(
          { exp: 0, features: ["oauth"], installation_id: "revoked-iid", tier: "basic", v: 1 },
          b64Decode(bindings.LICENSE_PRIVATE_KEY),
        ),
      }),
    ];
    for (const body of cases) {
      const response = await post("/oauth/start", body);
      expect(response.status).toBe(403);
    }
  });

  it("accepts a non-empty features list that omits oauth when the tier includes it", async () => {
    const response = await post(
      "/oauth/start",
      await startBody("lic-union", { license: await licenseFor("lic-union", { tier: "basic", features: ["accounts"] }) }),
    );
    expect(response.status).toBe(200);
  });

  it("accepts an empty features list when the tier includes oauth", async () => {
    const response = await post(
      "/oauth/start",
      await startBody("lic-empty", {
        license: await signLicense(
          { exp: 0, features: [], installation_id: "lic-empty", tier: "pro", v: 1 },
          b64Decode(bindings.LICENSE_PRIVATE_KEY),
        ),
      }),
    );
    expect(response.status).toBe(200);
  });

  it("rejects an unknown tier that does not list oauth", async () => {
    const response = await post(
      "/oauth/start",
      await startBody("lic-unknown", { license: await licenseFor("lic-unknown", { tier: "nope", features: ["bulk"] }) }),
    );
    expect(response.status).toBe(403);
  });

  it("accepts oauth listed on a tier that does not include it", async () => {
    const response = await post(
      "/oauth/start",
      await startBody("lic-listed-oauth", {
        license: await licenseFor("lic-listed-oauth", { tier: "nope", features: ["oauth"] }),
      }),
    );
    expect(response.status).toBe(200);
  });
});

describe("state and ports", () => {
  it("rejects a tampered state and an expired state", async () => {
    const started = await post("/oauth/start", await startBody("state-ok"));
    const authorize = new URL(((await started.json()) as { authorize_url: string }).authorize_url);
    const state = authorize.searchParams.get("state") || "";
    const tampered = state.slice(0, -1) + (state.endsWith("a") ? "b" : "a");
    const bad = await SELF.fetch(`https://broker.test/oauth/callback?auth_code=once&state=${encodeURIComponent(tampered)}`);
    expect(bad.status).toBe(400);
    expect(((await bad.json()) as { error: string }).error).toBe("bad_state");

    const expired = await issueState(
      {
        v: 1,
        iid: "state-exp",
        port: 8765,
        exe_pub: await exePub(),
        nonce: await nonce(),
        lh: "ab".repeat(32),
        exp: 1,
      },
      bindings.STATE_HMAC_KEY,
    );
    const old = await SELF.fetch(`https://broker.test/oauth/callback?code=once&state=${encodeURIComponent(expired)}`);
    expect(old.status).toBe(400);
    expect(((await old.json()) as { error: string }).error).toBe("state_expired");
  });

  it("rejects ports outside the configured range and a string port", async () => {
    for (const [iid, port] of [
      ["port-low", 80],
      ["port-high", 70000],
    ] as const) {
      const response = await post("/oauth/start", await startBody(iid, { port }));
      expect(response.status).toBe(400);
      expect(((await response.json()) as { error: string }).error).toBe("bad_port");
    }
    const asString = await startBody("port-str");
    const response = await post("/oauth/start", { ...asString, port: "443" });
    expect(response.status).toBe(400);
    expect(((await response.json()) as { error: string }).error).toBe("bad_request");
  });
});

describe("rate limit", () => {
  it("returns 429 after a valid license hits the installation limit", async () => {
    const iid = "rate-valid-iid";
    const license = await licenseFor(iid);
    let last = 0;
    for (let i = 0; i < 11; i++) {
      const response = await post("/oauth/start", await startBody(iid, { license }), {
        "cf-connecting-ip": `198.51.100.${i + 1}`,
      });
      last = response.status;
      await response.arrayBuffer();
    }
    expect(last).toBe(429);
    const fresh = await post("/oauth/start", await startBody("rate-fresh"), { "cf-connecting-ip": "198.51.100.200" });
    expect(fresh.status).toBe(200);
    await fresh.arrayBuffer();

    const revokeBody = {
      license: "not-a-real-license-value",
      installation_id: "rate-revoke",
      access_token: "not-the-real-token",
    };
    let revokeStatus = 0;
    for (let i = 0; i < 6; i++) {
      const response = await post("/token/revoke", revokeBody);
      revokeStatus = response.status;
      await response.arrayBuffer();
    }
    expect(revokeStatus).toBe(429);
  });

  it("rate limits rotating installation ids by IP before checking the license", async () => {
    let last = 0;
    for (let i = 0; i < 21; i++) {
      const response = await post(
        "/oauth/start",
        await startBody(`ip-rot-${i}`, { license: "not-a-real-license-value" }),
        { "cf-connecting-ip": "203.0.113.10" },
      );
      last = response.status;
      await response.arrayBuffer();
    }
    expect(last).toBe(429);
    const other = await post(
      "/oauth/start",
      await startBody("ip-rot-other", { license: "not-a-real-license-value" }),
      { "cf-connecting-ip": "203.0.113.11" },
    );
    expect(other.status).toBe(403);
  });
});

describe("callback", () => {
  it("seals a token, redirects, and keeps the token out of logs", async () => {
    const before = lines.length;
    const iid = "cb-ok";
    const body = await startBody(iid);
    const started = await post("/oauth/start", body);
    const authorize = new URL(((await started.json()) as { authorize_url: string }).authorize_url);
    const state = authorize.searchParams.get("state") || "";
    fetchMock
      .get("https://tiktok.test")
      .intercept({ path: "/open_api/v1.3/oauth2/access_token/", method: "POST" })
      .reply(
        200,
        JSON.stringify({
          code: 0,
          message: "OK",
          request_id: "rid-ok",
          data: { access_token: TOKEN, advertiser_ids: ["7123"], scope: [4] },
        }),
        { headers: { "content-type": "application/json" } },
      );
    const done = await SELF.fetch(`https://broker.test/oauth/callback?auth_code=auth-code-do-not-log&state=${encodeURIComponent(state)}`, {
      redirect: "manual",
    });
    expect(done.status).toBe(302);
    expect(done.headers.get("cache-control")).toBe("no-store");
    expect(done.headers.get("referrer-policy")).toBe("no-referrer");
    const location = done.headers.get("location") || "";
    expect(location.startsWith("http://localhost:8765/broker/finish?")).toBe(true);
    expect(location).not.toContain(TOKEN);
    expect(location).not.toContain(bindings.TIKTOK_APP_SECRET);
    expect(location).not.toContain("auth-code-do-not-log");
    const logged = lines.slice(before).join("\n");
    expect(logged).not.toContain(TOKEN);
    expect(logged).not.toContain(bindings.TIKTOK_APP_SECRET);
    expect(logged).not.toContain("auth-code-do-not-log");
  });

  it("redirects TikTok errors with code and request id, and redacts the log", async () => {
    const before = lines.length;
    const body = await startBody("cb-err");
    const started = await post("/oauth/start", body);
    const state = new URL(((await started.json()) as { authorize_url: string }).authorize_url).searchParams.get("state") || "";
    fetchMock
      .get("https://tiktok.test")
      .intercept({ path: "/open_api/v1.3/oauth2/access_token/", method: "POST" })
      .reply(
        200,
        JSON.stringify({
          code: 40101,
          message: `bad ${TOKEN} secret ${bindings.TIKTOK_APP_SECRET}`,
          request_id: "rid-err",
          data: { access_token: TOKEN },
        }),
        { headers: { "content-type": "application/json" } },
      );
    const done = await SELF.fetch(`https://broker.test/oauth/callback?code=auth-code-do-not-log&state=${encodeURIComponent(state)}`, {
      redirect: "manual",
    });
    expect(done.status).toBe(302);
    const location = done.headers.get("location") || "";
    expect(location).toContain("error=40101");
    expect(location).toContain("rid=rid-err");
    expect(location).not.toContain(TOKEN);
    expect(location).not.toContain(bindings.TIKTOK_APP_SECRET);
    const logged = lines.slice(before).join("\n");
    expect(logged).toContain("40101");
    expect(logged).toContain("rid-err");
    expect(logged).not.toContain(TOKEN);
    expect(logged).not.toContain(bindings.TIKTOK_APP_SECRET);
  });

  it("ignores manual mode and redirects only to localhost", async () => {
    const body = await startBody("cb-manual", { manual: 1 });
    const started = await post("/oauth/start", body);
    const state = new URL(((await started.json()) as { authorize_url: string }).authorize_url).searchParams.get("state") || "";
    fetchMock
      .get("https://tiktok.test")
      .intercept({ path: "/open_api/v1.3/oauth2/access_token/", method: "POST" })
      .reply(
        200,
        JSON.stringify({ code: 0, message: "OK", request_id: "rid-man", data: { access_token: TOKEN, advertiser_ids: [], scope: [] } }),
        { headers: { "content-type": "application/json" } },
      );
    const done = await SELF.fetch(`https://broker.test/oauth/callback?auth_code=auth-code-do-not-log&state=${encodeURIComponent(state)}`, {
      redirect: "manual",
    });
    expect(done.status).toBe(302);
    const location = done.headers.get("location") || "";
    expect(location.startsWith("http://localhost:8765/broker/finish?")).toBe(true);
    const html = await done.text();
    expect(html).not.toContain("Dán chuỗi");
    expect(html).not.toContain(TOKEN);
    expect(location).not.toContain(TOKEN);
  });
});

describe("seal", () => {
  it("round-trips, rejects a tampered blob, and rejects a bad signature", async () => {
    const pair = await crypto.subtle.generateKey({ name: "ECDH", namedCurve: "P-256" }, true, ["deriveBits"]);
    const exePkcs8 = new Uint8Array(await crypto.subtle.exportKey("pkcs8", pair.privateKey));
    const exeRaw = new Uint8Array(await crypto.subtle.exportKey("raw", pair.publicKey));
    const signing = await crypto.subtle.generateKey({ name: "Ed25519" }, true, ["sign", "verify"]);
    const payload = {
      access_token: TOKEN,
      advertiser_ids: ["1"],
      scope: [4],
      nonce: await nonce(),
      iid: "seal-iid",
      iat: 1700000000,
    };
    const sealed = await seal(payload, exeRaw, signing.privateKey);
    const opened = await openSeal(sealed.r, sealed.sig, sealed.n, signing.publicKey, exePkcs8, "seal-iid");
    expect(opened.access_token).toBe(TOKEN);
    const blob = b64uDecode(sealed.r);
    blob[blob.length - 2] ^= 0x01;
    await expect(openSeal(b64uEncode(blob), sealed.sig, sealed.n, signing.publicKey, exePkcs8, "seal-iid")).rejects.toThrow();
    const sigBytes = b64uDecode(sealed.sig);
    sigBytes[0] ^= 0x01;
    await expect(openSeal(sealed.r, b64uEncode(sigBytes), sealed.n, signing.publicKey, exePkcs8, "seal-iid")).rejects.toThrow();
  });

  it("matches the python seal vector in both directions", async () => {
    expect(canonical(vector.payload)).toBe(vector.plaintext);
    const signing = await crypto.subtle.importKey("pkcs8", source(b64Decode(vector.broker_pkcs8_b64)), { name: "Ed25519" }, true, ["sign"]);
    const again = await seal(vector.payload, b64uDecode(vector.exe_pub_b64u), signing, {
      iv: b64uDecode(vector.iv_b64u),
      ephemeralPkcs8: b64Decode(vector.eph_pkcs8_b64),
    });
    expect(again.r).toBe(vector.r);
    expect(again.sig).toBe(vector.sig);
    expect(again.n).toBe(vector.n);
    const publicKey = await crypto.subtle.importKey("spki", source(pemDer(vector.broker_public_pem)), { name: "Ed25519" }, false, ["verify"]);
    const opened = await openSeal(vector.r, vector.sig, vector.n, publicKey, b64Decode(vector.exe_pkcs8_b64), vector.payload.iid);
    expect(opened.access_token).toBe(vector.payload.access_token);
    expect(opened.advertiser_ids).toEqual(vector.payload.advertiser_ids);
  });
});

function pemDer(pem: string): Uint8Array {
  const body = pem.replace(/-----[^-]+-----/g, "").replace(/\s+/g, "");
  return b64Decode(body);
}
