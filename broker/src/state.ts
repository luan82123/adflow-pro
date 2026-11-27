import { b64uDecode, b64uEncode, canonical, source, utf8 } from "./codec";

export interface StatePayload {
  v: 1;
  iid: string;
  port: number;
  exe_pub: string;
  nonce: string;
  lh: string;
  exp: number;
}

async function hmacKey(secret: string): Promise<CryptoKey> {
  return crypto.subtle.importKey("raw", source(utf8(secret)), { name: "HMAC", hash: "SHA-256" }, false, ["sign", "verify"]);
}

export async function issueState(payload: StatePayload, secret: string): Promise<string> {
  const body = b64uEncode(utf8(canonical(payload)));
  const mac = new Uint8Array(await crypto.subtle.sign("HMAC", await hmacKey(secret), source(utf8(body))));
  return `${body}.${b64uEncode(mac)}`;
}

export type StateResult = { ok: true; payload: StatePayload } | { ok: false; reason: "bad" | "expired" };

export async function readState(token: string, secret: string, now = Math.floor(Date.now() / 1000)): Promise<StateResult> {
  const dot = token.indexOf(".");
  if (dot <= 0 || dot !== token.lastIndexOf(".")) return { ok: false, reason: "bad" };
  const body = token.slice(0, dot);
  const mac = token.slice(dot + 1);
  let macBytes: Uint8Array;
  let bodyBytes: Uint8Array;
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
  let payload: StatePayload;
  try {
    payload = JSON.parse(new TextDecoder().decode(bodyBytes)) as StatePayload;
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
