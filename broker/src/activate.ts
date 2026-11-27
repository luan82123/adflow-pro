import { b64Decode, pemToDer, source } from "./codec";
import type { D1Like, Env } from "./env";
import { signLicense, TIER_FEATURES } from "./license";

/**
 * Kích hoạt key bán sẵn: ADFLOW-XXXX-XXXX-XXXX (chữ hoa + số, bỏ 0/O/1/I).
 * Lần đầu: gắn key với installation_id của máy gửi lên (UPDATE ... WHERE installation_id IS NULL, nguyên tử).
 * Lần sau cùng máy: ký lại license (cài lại app trên đúng máy vẫn dùng được). Máy khác: từ chối.
 * Trả license adflow1 ký bằng khoá sản xuất (secret LICENSE_SIGNING_KEY), app kiểm offline như cũ.
 */

export const KEY_RE = /^ADFLOW(-[A-HJ-NP-Z2-9]{4}){3}$/;
const IID_RE = /^[0-9a-f]{32}$/;
const EMAIL_RE = /^[^\s@<>"',;]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$/;

export function normalizeEmail(raw: unknown): string {
  const email = String(raw ?? "").trim().toLowerCase();
  return email.length <= 254 && EMAIL_RE.test(email) ? email : "";
}
export const TIER_ACCOUNT_CAP: Record<string, number> = { basic: 5, pro: 0, agency: 0, ai: 0 };

export interface KeyRow {
  key: string;
  tier: string;
  days: number;
  customer: string | null;
  email?: string | null;
  max_accounts: number | null;
  installation_id: string | null;
  activated_at: number | null;
  exp: number | null;
  revoked: number;
}

export type ActivateResult =
  | { ok: true; license: string; tier: string; exp: number; customer: string }
  | { ok: false; error: string; status: number };

export function normalizeKey(raw: string): string {
  return String(raw || "")
    .toUpperCase()
    .replace(/[‐-―]/g, "-")
    .replace(/[\s_]+/g, "");
}

let readyFor = "";

async function licenseKey(env: Env): Promise<Uint8Array | null> {
  const raw = (env.LICENSE_SIGNING_KEY || "").trim();
  if (!raw) return null;
  let der: Uint8Array;
  try {
    der = raw.includes("BEGIN") ? pemToDer(raw) : b64Decode(raw);
  } catch {
    return null;
  }
  if (readyFor === raw) return der;
  try {
    await crypto.subtle.importKey("pkcs8", source(der), { name: "Ed25519" }, false, ["sign"]);
    readyFor = raw;
    return der;
  } catch {
    return null;
  }
}

async function readRow(db: D1Like, key: string): Promise<KeyRow | null> {
  return (await db.prepare("SELECT * FROM license_keys WHERE key = ?").bind(key).first()) as KeyRow | null;
}

export async function activate(
  env: Env,
  rawKey: string,
  iid: string,
  rawEmail: unknown = "",
  now = Math.floor(Date.now() / 1000),
): Promise<ActivateResult> {
  const key = normalizeKey(rawKey);
  if (!KEY_RE.test(key)) return { ok: false, error: "key_format", status: 400 };
  if (!IID_RE.test(iid)) return { ok: false, error: "bad_request", status: 400 };
  const email = normalizeEmail(rawEmail);
  if (!email) return { ok: false, error: "email_invalid", status: 400 };
  const db = env.LICENSE_DB;
  const der = await licenseKey(env);
  if (!db || !der) return { ok: false, error: "not_configured", status: 503 };

  let row = await readRow(db, key);
  if (!row) return { ok: false, error: "key_unknown", status: 404 };
  if (row.revoked) return { ok: false, error: "key_revoked", status: 403 };
  if (!row.installation_id) {
    const days = Math.max(1, Number(row.days) || 30);
    await db
      .prepare(
        "UPDATE license_keys SET installation_id = ?, activated_at = ?, exp = ?, email = ? WHERE key = ? AND installation_id IS NULL",
      )
      .bind(iid, now, now + days * 86400, email, key)
      .run();
    row = await readRow(db, key);
    if (!row) return { ok: false, error: "key_unknown", status: 404 };
  }
  if (row.installation_id !== iid) return { ok: false, error: "key_used", status: 409 };
  if (!row.email) {
    // Key kích hoạt trước khi có cột email: ghi email lần đầu được gửi lên.
    await db.prepare("UPDATE license_keys SET email = ? WHERE key = ? AND email IS NULL").bind(email, key).run();
    row.email = email;
  }
  const exp = Number(row.exp) || 0;
  if (exp && exp < now) return { ok: false, error: "key_expired", status: 403 };
  const tier = TIER_FEATURES[row.tier] ? row.tier : "basic";
  const cap = row.max_accounts === null || row.max_accounts === undefined ? TIER_ACCOUNT_CAP[tier] : Number(row.max_accounts);
  const customer = String(row.customer || row.email || key);
  const license = await signLicense(
    {
      v: 1,
      customer,
      tier,
      features: TIER_FEATURES[tier],
      max_ad_accounts: cap,
      exp,
      installation_id: iid,
      note: `key:${key}`,
    },
    der,
  );
  return { ok: true, license, tier, exp, customer };
}
