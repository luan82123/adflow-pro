import { b64uDecode, b64uEncode, canonical, pemToDer, sha256Hex, source, utf8 } from "./codec";

/** Sao từ license.py. Gói cộng dồn. */
export const TIER_FEATURES: Record<string, string[]> = {
  basic: ["oauth", "accounts", "bulk", "wizard"],
  pro: ["oauth", "accounts", "bulk", "wizard", "templates", "unlimited_accounts"],
  agency: ["oauth", "accounts", "bulk", "wizard", "templates", "unlimited_accounts", "asset_share", "roles"],
  ai: ["oauth", "accounts", "bulk", "wizard", "templates", "unlimited_accounts", "asset_share", "roles", "monitor"],
};

export type LicenseVerdict =
  | { ok: true; payload: Record<string, unknown>; hash: string }
  | { ok: false; reason: "format" | "signature" | "expired" | "installation" | "feature" | "revoked" | "key" };

let cachedKey: CryptoKey | null = null;
let cachedPem = "";

async function publicKey(pem: string): Promise<CryptoKey | null> {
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

export function parseRevoked(raw: string): Set<string> | null {
  try {
    const parsed = JSON.parse(raw || "[]");
    if (!Array.isArray(parsed)) return null;
    return new Set(parsed.map((item) => String(item).toLowerCase()));
  } catch {
    return null;
  }
}

function hasOauth(payload: Record<string, unknown>): boolean {
  const tier = String(payload.tier || "");
  const listed = Array.isArray(payload.features) ? payload.features.map((item) => String(item)) : [];
  const fromTier = TIER_FEATURES[tier] || [];
  // RC: effective features are the tier defaults union the payload list.
  const features = new Set([...fromTier, ...listed]);
  return features.has("oauth");
}

/**
 * Kiểm adflow1. Bám license.py: tách body, verify Ed25519 trên đúng byte body, exp 0 = không hết hạn.
 * oauth có khi tier hoặc payload.features chứa nó. installation_id phải có và khớp iid.
 */
export async function verifyLicense(
  token: string,
  pem: string,
  iid: string,
  revokedRaw: string,
  now = Math.floor(Date.now() / 1000),
): Promise<LicenseVerdict> {
  const parts = String(token || "").trim().split(".");
  if (parts.length !== 3 || parts[0] !== "adflow1") return { ok: false, reason: "format" };
  const key = await publicKey(pem);
  if (!key) return { ok: false, reason: "key" };
  let body: Uint8Array;
  let signature: Uint8Array;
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
  let payload: Record<string, unknown>;
  try {
    const parsed = JSON.parse(new TextDecoder().decode(body));
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return { ok: false, reason: "format" };
    payload = parsed as Record<string, unknown>;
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

export async function signLicense(payload: Record<string, unknown>, pkcs8: Uint8Array): Promise<string> {
  const key = await crypto.subtle.importKey("pkcs8", source(pkcs8), { name: "Ed25519" }, false, ["sign"]);
  const body = utf8(canonical(payload));
  const signature = new Uint8Array(await crypto.subtle.sign("Ed25519", key, source(body)));
  return `adflow1.${b64uEncode(body)}.${b64uEncode(signature)}`;
}
