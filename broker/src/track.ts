import { b64Decode, b64Encode, redact, source, utf8 } from "./codec";
import type { D1Like } from "./env";
import { verifyLicense } from "./license";

export interface TrackEnv {
  TRACK_DB: D1Like;
  LICENSE_PUBLIC_KEY: string;
  TIKTOK_API_BASE: string;
  /** JSON {installation_id: workspace}. Mã tài khoản không dùng được vì máy chủ Windows và Mac đánh số trùng nhau. */
  TRACK_INSTALLATIONS: string;
  /** Secret: 32 byte base64, mã hoá token Events API. */
  TRACK_KEY: string;
}

interface Ctx {
  waitUntil(promise: Promise<unknown>): void;
}

const PII_DAYS = 30;
const MAX_ATTEMPTS = 8;

const now = () => Math.floor(Date.now() / 1000);
const hex = (bytes: number) => [...crypto.getRandomValues(new Uint8Array(bytes))].map((b) => b.toString(16).padStart(2, "0")).join("");
const sql = (env: TrackEnv, text: string, ...values: unknown[]) => env.TRACK_DB.prepare(text).bind(...values);
const rows = async (env: TrackEnv, text: string, ...values: unknown[]) => (await sql(env, text, ...values).all()).results || [];

function json(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" },
  });
}

// ---------- click ----------

interface Link {
  ws: string;
  target_url: string;
}

/** Bản dự phòng của link trong Cache API: D1 lỗi thì người bấm vẫn phải tới được offer. */
async function findLink(env: TrackEnv, ctx: Ctx, slug: string): Promise<Link | null> {
  const key = new Request(`https://link.cache/${slug}`);
  const cache = (caches as unknown as { default: Cache }).default;
  try {
    const link = (await sql(env, "SELECT ws, target_url FROM links WHERE slug = ? AND active = 1", slug).first()) as Link | null;
    if (link) ctx.waitUntil(cache.put(key, new Response(JSON.stringify(link), { headers: { "cache-control": "max-age=86400" } })));
    return link;
  } catch (error) {
    console.error("link lookup", String(error));
    const hit = await cache.match(key);
    return hit ? ((await hit.json()) as Link) : null;
  }
}

/** Macro TikTok chưa được thay (xem trước, mở link trực tiếp) thì coi như không có. */
const adId = (value: string | null) => (value && /^\d{1,32}$/.test(value) ? value : "");

async function click(request: Request, env: TrackEnv, ctx: Ctx, slug: string): Promise<Response> {
  const link = await findLink(env, ctx, slug);
  if (!link) return new Response("Not found", { status: 404 });
  const id = hex(16);
  if (request.method === "GET") {
    const q = new URL(request.url).searchParams;
    const ttclid = q.get("ttclid") || "";
    const save = async () =>
      sql(
        env,
        "INSERT OR IGNORE INTO clicks (id, ws, slug, ts, ttclid, campaign_id, adgroup_id, creative_id, ip, ua) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        id, link.ws, slug, now(), ttclid.startsWith("__") ? "" : ttclid.slice(0, 1000), adId(q.get("c")), adId(q.get("g")), adId(q.get("a")),
        (request.headers.get("cf-connecting-ip") || "").slice(0, 60),
        (request.headers.get("user-agent") || "").slice(0, 400),
      ).run();
    ctx.waitUntil(save().catch(save).catch((error: unknown) => console.error("click lost", id, String(error))));
  }
  return new Response(null, {
    status: 302,
    headers: { Location: link.target_url.split("{click_id}").join(id), "cache-control": "no-store" },
  });
}

// ---------- postback ----------

const APPROVED = new Set(["approved", "approve", "confirmed", "paid", "success", "completed", "sale", "1"]);
const REJECTED = new Set(["rejected", "reject", "declined", "cancelled", "canceled", "refunded", "trash", "invalid"]);

/** Trạng thái lạ là pending: chưa chắc có tiền thì không tính là đã duyệt. Không gửi trạng thái = chỉ báo đơn đã chốt. */
export function mapStatus(raw: string): "pending" | "approved" | "rejected" {
  const text = raw.toLowerCase();
  if (!text || APPROVED.has(text)) return "approved";
  return REJECTED.has(text) ? "rejected" : "pending";
}

async function postback(request: Request, env: TrackEnv, ctx: Ctx, key: string): Promise<Response> {
  const ws = (await sql(env, "SELECT id, pixel_code, token_enc FROM workspaces WHERE postback_key = ?", key).first()) as
    | { id: string; pixel_code: string; token_enc: string }
    | null;
  if (!ws) return json({ ok: false, error: "not_found" }, 404);
  const params = new URL(request.url).searchParams;
  if (request.method === "POST") {
    const body = (await request.text()).slice(0, 20000);
    if ((request.headers.get("content-type") || "").includes("json")) {
      try {
        for (const [name, value] of Object.entries(JSON.parse(body) as Record<string, unknown>)) params.set(name, String(value ?? ""));
      } catch {
        return json({ ok: false, error: "bad_json" }, 400);
      }
    } else {
      new URLSearchParams(body).forEach((value, name) => params.set(name, value));
    }
  }
  const read = (name: string) => {
    const value = (params.get(name) || "").trim().slice(0, 200);
    return /^[{[#].*[}\]#]$/.test(value) ? "" : value; // macro của network chưa được thay
  };
  const clickId = read("click_id");
  const txid = read("txid") || clickId;
  if (!txid) return json({ ok: false, error: "missing_click_id" }, 400);
  const payoutText = read("payout");
  const payout = /^\d{1,12}(\.\d+)?$/.test(payoutText) ? Number(payoutText) : null;
  const currency = /^[A-Za-z]{3}$/.test(read("currency")) ? read("currency").toUpperCase() : "";
  const status = mapStatus(read("status"));

  const matched = (await sql(env, "SELECT ttclid FROM clicks WHERE id = ? AND ws = ?", clickId, ws.id).first()) as { ttclid: string } | null;
  const skip = !matched ? "no_click" : !matched.ttclid ? "no_ttclid" : !ws.pixel_code || !ws.token_enc ? "no_pixel" : status === "rejected" ? "rejected" : "";
  const saved = (await sql(
    env,
    // Báo lại «pending» tới muộn không được kéo lùi đơn đã duyệt hoặc đã huỷ. Đơn chưa kịp gửi mà bị huỷ thì thôi gửi.
    `INSERT INTO conversions (ws, txid, click_id, status, payout, currency, ts, send_state, last_error) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)
     ON CONFLICT (ws, txid) DO UPDATE SET
       status = CASE WHEN excluded.status = 'pending' THEN status ELSE excluded.status END,
       payout = coalesce(excluded.payout, payout),
       currency = CASE WHEN excluded.currency = '' THEN currency ELSE excluded.currency END,
       send_state = CASE WHEN send_state = 'queued' AND excluded.status = 'rejected' THEN 'skipped' ELSE send_state END
     RETURNING id, send_state`,
    ws.id, txid, clickId, status, payout, currency, now(), skip ? "skipped" : "queued", skip,
  ).first()) as { id: number; send_state: string };
  if (saved.send_state === "queued") ctx.waitUntil(send(env, saved.id));
  return json({ ok: true, matched: !!matched, status });
}

// ---------- gửi đơn về TikTok ----------

async function aesKey(env: TrackEnv): Promise<CryptoKey> {
  return crypto.subtle.importKey("raw", source(b64Decode(env.TRACK_KEY)), "AES-GCM", false, ["encrypt", "decrypt"]);
}

async function encryptToken(env: TrackEnv, ws: string, token: string): Promise<string> {
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const data = await crypto.subtle.encrypt({ name: "AES-GCM", iv, additionalData: source(utf8(ws)) }, await aesKey(env), source(utf8(token)));
  return `${b64Encode(iv)}.${b64Encode(new Uint8Array(data))}`;
}

async function decryptToken(env: TrackEnv, ws: string, stored: string): Promise<string> {
  const [iv, data] = stored.split(".").map((part) => source(b64Decode(part)));
  const plain = await crypto.subtle.decrypt({ name: "AES-GCM", iv, additionalData: source(utf8(ws)) }, await aesKey(env), data);
  return new TextDecoder().decode(plain);
}

async function send(env: TrackEnv, id: number): Promise<void> {
  // Giành lượt: postback và cron có thể cùng chạm một đơn. next_at lùi dần 5, 10, 20… phút.
  const job = (await sql(
    env,
    `UPDATE conversions SET attempts = attempts + 1, next_at = ?1 + 300 * (1 << attempts)
     WHERE id = ?2 AND send_state = 'queued' AND next_at <= ?1 RETURNING ws, click_id, payout, currency, ts, attempts`,
    now(), id,
  ).first()) as { ws: string; click_id: string; payout: number | null; currency: string; ts: number; attempts: number } | null;
  if (!job) return;
  let token = "";
  let error = "";
  try {
    const row = (await sql(
      env,
      `SELECT c.ttclid, c.ip, c.ua, w.pixel_code, w.token_enc, l.target_url FROM clicks c
       JOIN workspaces w ON w.id = c.ws JOIN links l ON l.slug = c.slug WHERE c.id = ? AND c.ws = ?`,
      job.click_id, job.ws,
    ).first()) as { ttclid: string; ip: string; ua: string; pixel_code: string; token_enc: string; target_url: string };
    token = await decryptToken(env, job.ws, row.token_enc);
    const user: Record<string, string> = { ttclid: row.ttclid };
    if (row.ip) user.ip = row.ip;
    if (row.ua) user.user_agent = row.ua;
    const event: Record<string, unknown> = {
      event: "Purchase",
      event_time: job.ts,
      event_id: `adflow-${id}`,
      user,
      page: { url: new URL(row.target_url).origin },
    };
    if (job.payout !== null && job.currency) event.properties = { value: job.payout, currency: job.currency };
    const response = await fetch(`${env.TIKTOK_API_BASE}/event/track/`, {
      method: "POST",
      headers: { "content-type": "application/json", "Access-Token": token },
      body: JSON.stringify({ event_source: "web", event_source_id: row.pixel_code, data: [event] }),
      signal: AbortSignal.timeout(15000),
    });
    const answer = (await response.json()) as { code?: unknown; message?: unknown };
    if (Number(answer.code ?? -1) !== 0) error = `${answer.code}: ${redact(String(answer.message || ""), [token])}`;
  } catch (cause) {
    error = redact(String(cause), [token]) || "network";
  }
  const state = !error ? "sent" : job.attempts >= MAX_ATTEMPTS ? "failed" : "queued";
  await sql(env, "UPDATE conversions SET send_state = ?, last_error = ? WHERE id = ? AND send_state = 'queued'", state, error, id).run();
}

// ---------- API cho app ----------

function workspaceOf(env: TrackEnv, iid: string): string {
  return new Map(Object.entries(JSON.parse(env.TRACK_INSTALLATIONS || "{}") as Record<string, string>)).get(iid) || "";
}

export function targetError(url: string): string {
  if (!url.includes("{click_id}")) return "target_click_id";
  try {
    const parsed = new URL(url.split("{click_id}").join("x"));
    // Mã click không được nằm trong tên miền.
    if (parsed.protocol !== "https:" || parsed.username || url.length > 2000 || url.split("/")[2].includes("{")) return "target_url";
  } catch {
    return "target_url";
  }
  return "";
}

async function overview(env: TrackEnv, ws: string): Promise<Response> {
  const since = now() - 30 * 86400;
  const [workspace, links, clicks, orders, recent] = await Promise.all([
    sql(env, "SELECT postback_key, pixel_code, token_enc <> '' AS has_token FROM workspaces WHERE id = ?", ws).first(),
    rows(env, "SELECT slug, name, target_url, active FROM links WHERE ws = ? ORDER BY created_at DESC, rowid DESC", ws),
    rows(env, "SELECT slug, COUNT(*) AS n FROM clicks WHERE ws = ? AND ts >= ? GROUP BY slug", ws, since),
    rows(
      env,
      "SELECT c.slug, COUNT(*) AS n FROM clicks c JOIN conversions v ON v.ws = c.ws AND v.click_id = c.id WHERE c.ws = ? AND c.ts >= ? AND v.status <> 'rejected' GROUP BY c.slug",
      ws, since,
    ),
    rows(
      env,
      `SELECT v.txid, v.status, v.payout, v.currency, v.ts, v.send_state, v.attempts, v.last_error, l.name AS link FROM conversions v
       LEFT JOIN clicks c ON c.id = v.click_id AND c.ws = v.ws LEFT JOIN links l ON l.slug = c.slug
       WHERE v.ws = ? ORDER BY v.id DESC LIMIT 50`,
      ws,
    ),
  ]);
  return json({ ok: true, workspace, links, clicks, orders, recent });
}

/** Tính theo ngày BẤM quảng cáo, để hoa hồng đứng cùng ngày với chi phí sinh ra nó. */
async function report(env: TrackEnv, ws: string, body: Record<string, unknown>): Promise<Response> {
  const column = body.level === "adgroup" ? "adgroup_id" : "campaign_id";
  const range = [ws, Number(body.start) || 0, Number(body.end) || 0];
  const [clicks, orders] = await Promise.all([
    rows(env, `SELECT ${column} AS id, COUNT(*) AS clicks FROM clicks WHERE ws = ? AND ts >= ? AND ts < ? AND ${column} <> '' GROUP BY 1`, ...range),
    rows(
      env,
      `SELECT c.${column} AS id, v.currency, SUM(v.status <> 'rejected') AS orders, SUM(v.status = 'approved') AS approved,
         SUM(CASE WHEN v.status = 'approved' THEN v.payout END) AS payout, SUM(v.status = 'approved' AND v.payout IS NULL) AS unpriced
       FROM clicks c JOIN conversions v ON v.ws = c.ws AND v.click_id = c.id
       WHERE c.ws = ? AND c.ts >= ? AND c.ts < ? AND c.${column} <> '' GROUP BY 1, 2`,
      ...range,
    ),
  ]);
  return json({ ok: true, clicks, orders });
}

async function api(request: Request, env: TrackEnv, path: string): Promise<Response> {
  let body: Record<string, unknown>;
  try {
    const parsed = JSON.parse((await request.text()).slice(0, 20000));
    if (!parsed || typeof parsed !== "object") throw new Error("not an object");
    body = parsed;
  } catch {
    return json({ ok: false, error: "bad_request" }, 400);
  }
  const iid = String(body.installation_id || "");
  const license = await verifyLicense(String(body.license || ""), env.LICENSE_PUBLIC_KEY, iid, "[]");
  if (!license.ok) return json({ ok: false, error: "license" }, 403);
  const ws = workspaceOf(env, iid);
  if (!ws) return json({ ok: false, error: "not_allowed" }, 403);
  await sql(env, "INSERT OR IGNORE INTO workspaces (id, postback_key) VALUES (?, ?)", ws, hex(24)).run();

  if (path === "/v1/overview") return overview(env, ws);
  if (path === "/v1/report") return report(env, ws, body);
  if (path === "/v1/links/create") {
    const name = String(body.name || "").trim().slice(0, 100);
    const target = String(body.target_url || "").trim();
    const problem = name ? targetError(target) : "name";
    if (problem) return json({ ok: false, error: problem }, 400);
    await sql(env, "INSERT INTO links (slug, ws, name, target_url, created_at) VALUES (?, ?, ?, ?, ?)", hex(5), ws, name, target, now()).run();
    return json({ ok: true });
  }
  if (path === "/v1/links/toggle") {
    await sql(env, "UPDATE links SET active = ? WHERE slug = ? AND ws = ?", body.active ? 1 : 0, String(body.slug || ""), ws).run();
    return json({ ok: true });
  }
  if (path === "/v1/pixel") {
    const code = String(body.pixel_code || "").trim();
    const token = String(body.token || "").trim();
    if (!/^[A-Za-z0-9]{6,40}$/.test(code)) return json({ ok: false, error: "pixel_code" }, 400);
    if (!/^[\x21-\x7e]{16,500}$/.test(token)) return json({ ok: false, error: "pixel_token" }, 400);
    await sql(env, "UPDATE workspaces SET pixel_code = ?, token_enc = ? WHERE id = ?", code, await encryptToken(env, ws, token), ws).run();
    return json({ ok: true });
  }
  if (path === "/v1/postback/rotate") {
    await sql(env, "UPDATE workspaces SET postback_key = ? WHERE id = ?", hex(24), ws).run();
    return json({ ok: true });
  }
  return json({ ok: false, error: "not_found" }, 404);
}

export default {
  async fetch(request: Request, env: TrackEnv, ctx: Ctx): Promise<Response> {
    const path = new URL(request.url).pathname;
    try {
      const slug = path.match(/^\/c\/([a-f0-9]{10})$/)?.[1];
      if (slug && (request.method === "GET" || request.method === "HEAD")) return await click(request, env, ctx, slug);
      const key = path.match(/^\/p\/([a-f0-9]{48})$/)?.[1];
      if (key && (request.method === "GET" || request.method === "POST")) return await postback(request, env, ctx, key);
      if (path.startsWith("/v1/") && request.method === "POST") return await api(request, env, path);
      if (path === "/healthz") return json({ ok: true, service: "adflow-track" });
      return json({ ok: false, error: "not_found" }, 404);
    } catch (error) {
      // 500 để network tự gửi lại postback. Chỉ log phần đầu đường dẫn, vì phần sau là khoá postback.
      console.error(path.slice(0, 3), String(error));
      return json({ ok: false, error: "error" }, 500);
    }
  },
  async scheduled(_event: unknown, env: TrackEnv): Promise<void> {
    const due = (await rows(env, "SELECT id FROM conversions WHERE send_state = 'queued' AND next_at <= ? LIMIT 20", now())) as { id: number }[];
    for (const { id } of due) await send(env, id);
    // shortcut: 1.000 click mỗi 5 phút (288.000/ngày), tăng LIMIT khi vượt.
    await sql(env, "UPDATE clicks SET ip = '', ua = '' WHERE id IN (SELECT id FROM clicks WHERE ip <> '' AND ts < ? LIMIT 1000)", now() - PII_DAYS * 86400).run();
  },
};
