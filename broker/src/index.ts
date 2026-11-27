import { b64Decode, b64uDecode, source } from "./codec";
import { activate } from "./activate";
import { handleAccounts } from "./accounts";
import { VERSION, type Env } from "./env";
import { verifyLicense } from "./license";
import { allow } from "./ratelimit";
import { seal, type SealPayload } from "./seal";
import { issueState, readState, type StatePayload } from "./state";
import { exchange, revoke as revokeToken } from "./tiktok";

function withHeaders(response: Response): Response {
  const headers = new Headers(response.headers);
  headers.set("Cache-Control", "no-store");
  headers.set("Referrer-Policy", "no-referrer");
  headers.set("X-Frame-Options", "DENY");
  headers.set("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'");
  return new Response(response.body, { status: response.status, headers });
}

function json(data: unknown, status = 200): Response {
  return withHeaders(
    new Response(JSON.stringify(data), {
      status,
      headers: { "content-type": "application/json; charset=utf-8" },
    }),
  );
}

function methodNotAllowed(allowHeader: string): Response {
  const response = json({ ok: false, error: "method_not_allowed" }, 405);
  const headers = new Headers(response.headers);
  headers.set("Allow", allowHeader);
  return new Response(response.body, { status: 405, headers });
}

function bounds(env: Env): { min: number; max: number } {
  const min = Number(env.PORT_MIN);
  const max = Number(env.PORT_MAX);
  return {
    min: Number.isInteger(min) ? min : 1024,
    max: Number.isInteger(max) ? max : 65535,
  };
}

function portOk(port: number, env: Env): boolean {
  const { min, max } = bounds(env);
  return port >= min && port <= max && port <= 65535;
}

interface StartBody {
  license: string;
  installation_id: string;
  exe_pub: string;
  port: number;
  nonce: string;
}

function parseStart(raw: unknown): StartBody | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const body = raw as Record<string, unknown>;
  if (typeof body.license !== "string" || body.license.length < 10 || body.license.length > 8000) return null;
  if (typeof body.installation_id !== "string" || !/^[\w-]{1,128}$/.test(body.installation_id)) return null;
  if (typeof body.exe_pub !== "string" || body.exe_pub.length > 200) return null;
  if (typeof body.nonce !== "string" || body.nonce.length < 22 || body.nonce.length > 200) return null;
  if (typeof body.port !== "number" || !Number.isInteger(body.port)) return null;
  let point: Uint8Array;
  let nonce: Uint8Array;
  try {
    point = b64uDecode(body.exe_pub);
    nonce = b64uDecode(body.nonce);
  } catch {
    return null;
  }
  if (point.length !== 65 || point[0] !== 0x04 || nonce.length < 16) return null;
  return {
    license: body.license.trim(),
    installation_id: body.installation_id,
    exe_pub: body.exe_pub,
    port: body.port,
    nonce: body.nonce,
  };
}

let signingKeyCache: CryptoKey | null = null;
let signingKeyRaw = "";

async function signingKey(env: Env): Promise<CryptoKey | null> {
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

function finishLocation(port: number, params: Record<string, string>): string {
  const url = new URL(`http://localhost:${port}/broker/finish`);
  for (const [key, value] of Object.entries(params)) url.searchParams.set(key, value);
  return url.toString();
}

function redirect(location: string): Response {
  return withHeaders(new Response(null, { status: 302, headers: { Location: location } }));
}

function callbackError(state: StatePayload, error: string, requestId: string): Response {
  return redirect(finishLocation(state.port, { error, rid: requestId, n: state.nonce }));
}

const PLACEHOLDER_APP_ID = "0000000000000000000";

function appIdConfigured(env: Env): boolean {
  const id = (env.TIKTOK_APP_ID || "").trim();
  return Boolean(id) && id !== PLACEHOLDER_APP_ID;
}

function clientIp(request: Request): string {
  return (request.headers.get("cf-connecting-ip") || "unknown").slice(0, 200);
}

function gate(env: Env, binding: Env["RL_START"]): Env["RL_START"] {
  return env.RATE_LIMIT_BACKEND === "memory" ? undefined : binding;
}

async function readJson(request: Request): Promise<unknown | "too-big" | "bad"> {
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

function redirectUri(request: Request, env: Env): string {
  const configured = (env.TIKTOK_REDIRECT_URI || "").trim();
  if (configured) return configured;
  return new URL("/oauth/callback", request.url).toString();
}

async function start(request: Request, env: Env): Promise<Response> {
  const parsed = await readJson(request);
  if (parsed === "too-big" || parsed === "bad") return json({ ok: false, error: "bad_request" }, 400);
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return json({ ok: false, error: "bad_request" }, 400);
  const licenseText = (parsed as Record<string, unknown>).license;
  if (typeof licenseText !== "string" || !licenseText.trim()) return json({ ok: false, error: "license" }, 403);
  if (!appIdConfigured(env)) return json({ ok: false, error: "app_id" }, 503);
  const body = parseStart(parsed);
  if (!body) return json({ ok: false, error: "bad_request" }, 400);
  if (!(await allow(gate(env, env.RL_IP_START), "ip-start", clientIp(request), 20, 60))) {
    return json({ ok: false, error: "rate_limited" }, 429);
  }
  const license = await verifyLicense(body.license, env.LICENSE_PUBLIC_KEY, body.installation_id, env.REVOKED_LICENSES);
  if (!license.ok) return json({ ok: false, error: "license" }, 403);
  if (!(await allow(gate(env, env.RL_START), "start", body.installation_id, 10, 60))) {
    return json({ ok: false, error: "rate_limited" }, 429);
  }
  if (!portOk(body.port, env)) return json({ ok: false, error: "bad_port" }, 400);
  const exp = Math.floor(Date.now() / 1000) + 900;
  const payload: StatePayload = {
    v: 1,
    iid: body.installation_id,
    port: body.port,
    exe_pub: body.exe_pub,
    nonce: body.nonce,
    lh: license.hash,
    exp,
  };
  let authorize: URL;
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

async function callback(request: Request, env: Env): Promise<Response> {
  const url = new URL(request.url);
  const authCode = url.searchParams.get("auth_code") || url.searchParams.get("code") || "";
  const stateToken = url.searchParams.get("state") || "";
  if (!authCode || !stateToken) return json({ ok: false, error: "bad_request" }, 400);
  const state = await readState(stateToken, env.STATE_HMAC_KEY);
  if (!state.ok) return json({ ok: false, error: state.reason === "expired" ? "state_expired" : "bad_state" }, 400);
  let revoked: Set<string>;
  try {
    const parsed = JSON.parse(env.REVOKED_LICENSES || "[]");
    if (!Array.isArray(parsed)) return json({ ok: false, error: "revoked" }, 403);
    revoked = new Set(parsed.map((item) => String(item).toLowerCase()));
  } catch {
    return json({ ok: false, error: "revoked" }, 403);
  }
  if (revoked.has(state.payload.lh.toLowerCase())) return json({ ok: false, error: "revoked" }, 403);
  const ip = clientIp(request);
  if (!(await allow(gate(env, env.RL_CALLBACK), "callback", ip, 20, 60))) return json({ ok: false, error: "rate_limited" }, 429);
  const traded = await exchange(env.TIKTOK_API_BASE, env.TIKTOK_APP_ID, env.TIKTOK_APP_SECRET, authCode);
  if (!traded.ok || !traded.access_token) {
    const code = traded.ok ? "empty" : traded.code;
    const rid = traded.ok ? "" : traded.request_id;
    return callbackError(state.payload, code, rid);
  }
  const key = await signingKey(env);
  if (!key) return json({ ok: false, error: "error" }, 500);
  const payload: SealPayload = {
    access_token: traded.access_token,
    advertiser_ids: traded.advertiser_ids,
    scope: traded.scope,
    nonce: state.payload.nonce,
    iid: state.payload.iid,
    iat: Math.floor(Date.now() / 1000),
  };
  const sealed = await seal(payload, b64uDecode(state.payload.exe_pub), key);
  return redirect(finishLocation(state.payload.port, { r: sealed.r, sig: sealed.sig, n: sealed.n }));
}

async function revoke(request: Request, env: Env): Promise<Response> {
  const parsed = await readJson(request);
  if (parsed === "too-big" || parsed === "bad" || !parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    return json({ ok: false, error: "bad_request" }, 400);
  }
  const body = parsed as Record<string, unknown>;
  if (typeof body.license !== "string" || typeof body.installation_id !== "string" || typeof body.access_token !== "string") {
    return json({ ok: false, error: "bad_request" }, 400);
  }
  if (!/^[\w-]{1,128}$/.test(body.installation_id) || body.access_token.length < 8 || body.access_token.length > 4096) {
    return json({ ok: false, error: "bad_request" }, 400);
  }
  if (!appIdConfigured(env)) return json({ ok: false, error: "app_id" }, 503);
  if (!(await allow(gate(env, env.RL_IP_REVOKE), "ip-revoke", clientIp(request), 5, 60))) {
    return json({ ok: false, error: "rate_limited" }, 429);
  }
  const license = await verifyLicense(body.license, env.LICENSE_PUBLIC_KEY, body.installation_id, env.REVOKED_LICENSES);
  if (!license.ok) return json({ ok: false, error: "license" }, 403);
  if (!(await allow(gate(env, env.RL_REVOKE), "revoke", body.installation_id, 5, 60))) {
    return json({ ok: false, error: "rate_limited" }, 429);
  }
  const result = await revokeToken(env.TIKTOK_API_BASE, env.TIKTOK_APP_ID, env.TIKTOK_APP_SECRET, body.access_token);
  const code = result.ok ? 0 : /^-?\d+$/.test(result.code) ? Number(result.code) : result.code;
  return json({ ok: result.ok, code, request_id: result.ok ? result.request_id : result.request_id });
}

async function activateRoute(request: Request, env: Env): Promise<Response> {
  const parsed = await readJson(request);
  if (parsed === "too-big" || parsed === "bad" || !parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    return json({ ok: false, error: "bad_request" }, 400);
  }
  const body = parsed as Record<string, unknown>;
  if (typeof body.key !== "string" || typeof body.installation_id !== "string" || body.key.length > 64) {
    return json({ ok: false, error: "bad_request" }, 400);
  }
  // Chặn dò key: 10 lần / phút / IP.
  if (!(await allow(gate(env, env.RL_ACTIVATE), "activate", clientIp(request), 10, 60))) {
    return json({ ok: false, error: "rate_limited" }, 429);
  }
  const result = await activate(env, body.key, body.installation_id, body.email);
  if (!result.ok) return json({ ok: false, error: result.error }, result.status);
  return json({ ok: true, license: result.license, tier: result.tier, exp: result.exp, customer: result.customer });
}

function route(pathname: string): string {
  if (pathname.length > 1 && pathname.endsWith("/")) return pathname.slice(0, -1);
  return pathname;
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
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
        return await revoke(request, env);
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
  },
};
