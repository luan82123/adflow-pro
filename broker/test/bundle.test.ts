import worker from "../dist-deploy/worker.mjs";
import metadata from "../dist-deploy/metadata.json";
import { describe, expect, it } from "vitest";

const REDIRECT = "https://adflow-broker.adflowpro.workers.dev/oauth/callback";

const env = {
  TIKTOK_APP_ID: "0000000000000000000",
  TIKTOK_AUTH_BASE: "https://tiktok.test/portal/auth",
  TIKTOK_API_BASE: "https://tiktok.test/open_api/v1.3",
  TIKTOK_REDIRECT_URI: REDIRECT,
  LICENSE_PUBLIC_KEY: "",
  REVOKED_LICENSES: "[]",
  PORT_MIN: "1024",
  PORT_MAX: "65535",
  TIKTOK_APP_SECRET: "not-a-real-secret",
  STATE_HMAC_KEY: "not-a-real-hmac",
  BROKER_SIGNING_KEY: "",
};

describe("bundled worker.mjs", () => {
  it("serves healthz from the bundle", async () => {
    const response = await worker.fetch(new Request("https://adflow-broker.adflowpro.workers.dev/healthz"), env);
    expect(response.status).toBe(200);
    expect(response.headers.get("cache-control")).toBe("no-store");
    expect(await response.json()).toEqual({ ok: true, version: "1", app_id_configured: false });
  });

  it("fails closed while the app id is still the placeholder", async () => {
    const response = await worker.fetch(
      new Request("https://adflow-broker.adflowpro.workers.dev/oauth/start", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ license: "not-a-real-license" }),
      }),
      env,
    );
    expect(response.status).toBe(503);
    expect(((await response.json()) as { error: string }).error).toBe("app_id");
  });

  it("rejects /oauth/start without a license", async () => {
    const response = await worker.fetch(
      new Request("https://adflow-broker.adflowpro.workers.dev/oauth/start", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: "{}",
      }),
      env,
    );
    expect(response.status).toBe(403);
    expect(((await response.json()) as { error: string }).error).toBe("license");
  });
});

describe("upload metadata", () => {
  it("matches the script-upload shape and contains no secret values", () => {
    expect(metadata.main_module).toBe("worker.mjs");
    expect(metadata.compatibility_date).toBe("2026-03-10");
    expect(metadata.compatibility_flags).toEqual([]);
    expect(metadata.keep_bindings).toEqual(["secret_text"]);
    const redirect = metadata.bindings.find((binding) => binding.name === "TIKTOK_REDIRECT_URI");
    expect(redirect).toMatchObject({ type: "plain_text", text: REDIRECT });
    expect(metadata.bindings.some((binding) => binding.type === "secret_text")).toBe(false);
    expect(metadata.bindings.some((binding) => binding.type === "kv_namespace")).toBe(false);
    expect(metadata.bindings.filter((binding) => binding.type === "ratelimit").map((binding) => binding.name)).toEqual([
      "RL_START",
      "RL_CALLBACK",
      "RL_REVOKE",
      "RL_IP_START",
      "RL_IP_REVOKE",
      "RL_ACTIVATE",
    ]);
    expect(metadata.bindings.find((binding) => binding.name === "LICENSE_DB")).toMatchObject({ type: "d1" });
    const blob = JSON.stringify(metadata);
    expect(blob).not.toContain("TIKTOK_APP_SECRET");
    expect(blob).not.toContain("STATE_HMAC_KEY");
    expect(blob).not.toContain("BROKER_SIGNING_KEY");
    expect(blob).not.toContain("LICENSE_SIGNING_KEY");
    expect(blob).not.toContain("BEGIN PRIVATE");
  });
});
