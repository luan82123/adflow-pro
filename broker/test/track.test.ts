import { env, fetchMock } from "cloudflare:test";
import { afterEach, beforeAll, beforeEach, describe, expect, it } from "vitest";
import { b64Decode } from "../src/codec";
import { signLicense } from "../src/license";
import worker, { mapStatus, targetError, type TrackEnv } from "../src/track";
import schema from "../track-schema.sql?raw";

const bindings = env as unknown as TrackEnv & { LICENSE_PRIVATE_KEY: string };
const BASE = "https://track.test";
const IID_A = "a".repeat(32);
const IID_B = "b".repeat(32);
const TARGET = "https://offer.test/x?sub1={click_id}";

async function run(request: Request, target: TrackEnv = bindings): Promise<Response> {
  const pending: Promise<unknown>[] = [];
  const response = await worker.fetch(request, target, { waitUntil: (p) => void pending.push(p) });
  await Promise.all(pending);
  return response;
}

const one = async (text: string, ...values: unknown[]) => (await bindings.TRACK_DB.prepare(text).bind(...values).first()) as Record<string, any>;
const exec = (text: string, ...values: unknown[]) => bindings.TRACK_DB.prepare(text).bind(...values).run();

async function api(path: string, body: Record<string, unknown> = {}, iid = IID_A) {
  const license = await signLicense({ v: 1, tier: "pro", exp: 0, installation_id: iid }, b64Decode(bindings.LICENSE_PRIVATE_KEY));
  const res = await run(new Request(BASE + path, { method: "POST", body: JSON.stringify({ license, installation_id: iid, ...body }) }));
  return { status: res.status, body: (await res.json()) as Record<string, any> };
}

async function newLink(iid = IID_A): Promise<string> {
  expect((await api("/v1/links/create", { name: "Offer 1", target_url: TARGET }, iid)).status).toBe(200);
  return (await api("/v1/overview", {}, iid)).body.links[0].slug;
}

async function doClick(slug: string, query = "ttclid=TT1&c=111&g=222&a=333"): Promise<string> {
  const res = await run(new Request(`${BASE}/c/${slug}?${query}`, { headers: { "cf-connecting-ip": "9.9.9.9", "user-agent": "UA" } }));
  expect(res.status).toBe(302);
  return new URL(res.headers.get("location")!).searchParams.get("sub1")!;
}

const pbKey = async (iid = IID_A) => (await api("/v1/overview", {}, iid)).body.workspace.postback_key as string;
const postback = (key: string, query: string) => run(new Request(`${BASE}/p/${key}?${query}`));
const setPixel = () => api("/v1/pixel", { pixel_code: "CPIXEL123", token: "secret-token-0123456789" });

function tiktok(code: number, seen: any[] = []) {
  fetchMock
    .get("https://tiktok.test")
    .intercept({ path: "/open_api/v1.3/event/track/", method: "POST" })
    .reply(200, (opts: any) => {
      seen.push(JSON.parse(String(opts.body)));
      return JSON.stringify({ code, message: code ? "bad secret-token-0123456789" : "OK" });
    });
  return seen;
}

beforeAll(() => {
  fetchMock.activate();
  fetchMock.disableNetConnect();
});
beforeEach(async () => {
  for (const stmt of schema.replace(/--.*$/gm, "").split(";").map((s: string) => s.trim()).filter(Boolean)) await exec(stmt);
  for (const table of ["workspaces", "links", "clicks", "conversions"]) await exec(`DELETE FROM ${table}`);
});
afterEach(() => fetchMock.assertNoPendingInterceptors());

describe("access", () => {
  it("rejects a bad license and an installation that is not listed", async () => {
    expect((await api("/v1/overview", { license: "adflow1.x.y" })).status).toBe(403);
    expect((await api("/v1/overview", {}, "c".repeat(32))).body.error).toBe("not_allowed");
  });
  it("keeps workspaces apart", async () => {
    const slug = await newLink();
    expect((await api("/v1/overview", {}, IID_B)).body.links).toEqual([]);
    await api("/v1/links/toggle", { slug, active: false }, IID_B);
    const id = await doClick(slug);
    const res = await postback(await pbKey(IID_B), `click_id=${id}&payout=5&currency=USD`);
    expect(((await res.json()) as any).matched).toBe(false);
  });
});

describe("click", () => {
  it("records ids and redirects with the click id", async () => {
    const id = await doClick(await newLink());
    expect(await one("SELECT * FROM clicks WHERE id = ?", id)).toMatchObject({ ttclid: "TT1", campaign_id: "111", adgroup_id: "222", creative_id: "333", ip: "9.9.9.9" });
  });
  it("drops macros TikTok did not fill in", async () => {
    const id = await doClick(await newLink(), "ttclid=__CLICKID__&c=__CAMPAIGN_ID__");
    expect(await one("SELECT ttclid, campaign_id FROM clicks WHERE id = ?", id)).toEqual({ ttclid: "", campaign_id: "" });
  });
  it("still redirects when the database is down", async () => {
    const slug = await newLink();
    await doClick(slug);
    const prepare = () => {
      throw new Error("D1 down");
    };
    const down = { ...bindings, TRACK_DB: { prepare } } as unknown as TrackEnv;
    const res = await run(new Request(`${BASE}/c/${slug}`), down);
    expect(res.status).toBe(302);
    expect(res.headers.get("location")).toMatch(/^https:\/\/offer\.test\/x\?sub1=[a-f0-9]{32}$/);
  });
  it("404s a link that is off, and HEAD is not a click", async () => {
    const slug = await newLink();
    expect((await run(new Request(`${BASE}/c/${slug}`, { method: "HEAD" }))).status).toBe(302);
    expect((await one("SELECT COUNT(*) AS n FROM clicks")).n).toBe(0);
    await api("/v1/links/toggle", { slug, active: false });
    expect((await run(new Request(`${BASE}/c/${slug}`))).status).toBe(404);
  });
  it("only accepts https targets that carry the click id", () => {
    expect(targetError(TARGET)).toBe("");
    expect(targetError("https://offer.test/x")).toBe("target_click_id");
    expect(targetError("http://offer.test/{click_id}")).toBe("target_url");
    expect(targetError("https://{click_id}.offer.test/")).toBe("target_url");
    expect(targetError("javascript:alert('{click_id}')")).toBe("target_url");
  });
});

describe("postback", () => {
  it("maps statuses; unknown ones stay pending", () => {
    expect(["", "Approved", "1", "trash", "hold"].map(mapStatus)).toEqual(["approved", "approved", "approved", "rejected", "pending"]);
  });
  it("updates one order instead of counting it again, and pending cannot undo approved", async () => {
    const id = await doClick(await newLink());
    const key = await pbKey();
    await postback(key, `click_id=${id}&txid=T1&status=pending&payout=5&currency=usd`);
    await postback(key, `click_id=${id}&txid=T1&status=approved&payout=7.5&currency=USD`);
    await postback(key, `click_id=${id}&txid=T1&status=pending`);
    expect((await one("SELECT COUNT(*) AS n FROM conversions")).n).toBe(1);
    expect(await one("SELECT status, payout, currency, last_error FROM conversions")).toEqual({ status: "approved", payout: 7.5, currency: "USD", last_error: "no_pixel" });
  });
  it("keeps an unmatched order and an unreadable payout, without inventing a number", async () => {
    const res = await postback(await pbKey(), "click_id=unknown&payout={payout}&currency=USD");
    expect(await res.json()).toMatchObject({ ok: true, matched: false });
    expect(await one("SELECT payout, send_state FROM conversions")).toEqual({ payout: null, send_state: "skipped" });
  });
  it("accepts form and JSON bodies; a rotated key stops working", async () => {
    const key = await pbKey();
    await run(new Request(`${BASE}/p/${key}`, { method: "POST", body: new URLSearchParams({ click_id: "f", payout: "1", currency: "USD" }) }));
    await run(new Request(`${BASE}/p/${key}`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ click_id: "j", payout: 2 }) }));
    expect((await one("SELECT SUM(payout) AS s FROM conversions")).s).toBe(3);
    await api("/v1/postback/rotate");
    expect((await postback(key, "click_id=f")).status).toBe(404);
  });
});

describe("events to TikTok", () => {
  it("sends one Purchase per order and stores the token encrypted", async () => {
    await setPixel();
    expect((await one("SELECT token_enc FROM workspaces")).token_enc).not.toContain("secret-token");
    const id = await doClick(await newLink());
    const seen = tiktok(0);
    const key = await pbKey();
    await postback(key, `click_id=${id}&txid=T1&status=pending&payout=5&currency=USD`);
    await postback(key, `click_id=${id}&txid=T1&status=approved&payout=5&currency=USD`);
    expect(seen).toHaveLength(1);
    expect(seen[0]).toMatchObject({
      event_source: "web",
      event_source_id: "CPIXEL123",
      data: [{ event: "Purchase", user: { ttclid: "TT1", ip: "9.9.9.9", user_agent: "UA" }, properties: { value: 5, currency: "USD" } }],
    });
    expect(await one("SELECT send_state FROM conversions")).toEqual({ send_state: "sent" });
  });
  it("retries on the schedule, hides the token in the error, and gives up in the end", async () => {
    await setPixel();
    const id = await doClick(await newLink());
    tiktok(40001);
    await postback(await pbKey(), `click_id=${id}&payout=5&currency=USD`);
    const row = await one("SELECT send_state, attempts, last_error FROM conversions");
    expect(row).toMatchObject({ send_state: "queued", attempts: 1 });
    expect(row.last_error).toContain("40001");
    expect(row.last_error).not.toContain("secret-token");
    await worker.scheduled(null, bindings); // chưa tới giờ: không gọi TikTok
    expect((await one("SELECT attempts FROM conversions")).attempts).toBe(1);
    await exec("UPDATE conversions SET next_at = 0, attempts = 7");
    tiktok(40001);
    await worker.scheduled(null, bindings);
    expect((await one("SELECT send_state FROM conversions")).send_state).toBe("failed");
  });
  it("does not send a rejected order", async () => {
    await setPixel();
    const id = await doClick(await newLink());
    await postback(await pbKey(), `click_id=${id}&status=rejected`);
    expect(await one("SELECT send_state, last_error FROM conversions")).toEqual({ send_state: "skipped", last_error: "rejected" });
  });
});

describe("report and cleanup", () => {
  it("groups by campaign and currency, and only approved orders carry money", async () => {
    const slug = await newLink();
    const [a, b, c] = [await doClick(slug), await doClick(slug), await doClick(slug)];
    const key = await pbKey();
    await postback(key, `click_id=${a}&status=approved&payout=10&currency=USD`);
    await postback(key, `click_id=${b}&status=pending&payout=99&currency=USD`);
    await postback(key, `click_id=${c}&status=rejected&payout=99&currency=USD`);
    const end = Math.floor(Date.now() / 1000) + 10;
    const { body } = await api("/v1/report", { level: "campaign", start: end - 100, end });
    expect(body.clicks).toEqual([{ id: "111", clicks: 3 }]);
    expect(body.orders).toEqual([{ id: "111", currency: "USD", orders: 2, approved: 1, payout: 10, unpriced: 0 }]);
    expect((await api("/v1/report", { level: "adgroup", start: end, end: end + 1 })).body.clicks).toEqual([]);
  });
  it("wipes ip and user agent after 30 days", async () => {
    const id = await doClick(await newLink());
    await exec("UPDATE clicks SET ts = ts - 31 * 86400");
    await worker.scheduled(null, bindings);
    expect(await one("SELECT ip, ua, ttclid FROM clicks WHERE id = ?", id)).toEqual({ ip: "", ua: "", ttclid: "TT1" });
  });
});
