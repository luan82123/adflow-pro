import { redact } from "./codec";

export interface TikTokOk {
  ok: true;
  access_token: string;
  advertiser_ids: string[];
  scope: number[];
  request_id: string;
}

export interface TikTokFail {
  ok: false;
  code: string;
  message: string;
  request_id: string;
}

function logTikTok(code: string, message: string, requestId: string, secrets: string[]): void {
  console.warn(JSON.stringify({ code, message: redact(message, secrets), request_id: requestId }));
}

async function callTikTok(url: string, body: Record<string, string>, secrets: string[], accessToken = ""): Promise<TikTokOk | TikTokFail> {
  const headers: Record<string, string> = {
    "content-type": "application/json",
    accept: "application/json",
  };
  if (accessToken) headers["Access-Token"] = accessToken;
  let response: Response;
  try {
    response = await fetch(url, {
      method: "POST",
      headers,
      body: JSON.stringify(body),
      redirect: "manual",
    });
  } catch {
    const fail = { ok: false as const, code: "network", message: "network", request_id: "" };
    logTikTok(fail.code, fail.message, fail.request_id, secrets);
    return fail;
  }
  if (response.status >= 300 && response.status < 400) {
    const fail = { ok: false as const, code: "redirect", message: "redirect", request_id: "" };
    logTikTok(fail.code, fail.message, fail.request_id, secrets);
    return fail;
  }
  let payload: Record<string, unknown> = {};
  try {
    const parsed = await response.json();
    if (parsed && typeof parsed === "object") payload = parsed as Record<string, unknown>;
  } catch {
    const fail = { ok: false as const, code: String(response.status || "http"), message: "not json", request_id: "" };
    logTikTok(fail.code, fail.message, fail.request_id, secrets);
    return fail;
  }
  const data = (payload.data && typeof payload.data === "object" ? payload.data : {}) as Record<string, unknown>;
  const echoed = [String(data.access_token || ""), String(data.auth_code || ""), accessToken].filter((item) => item.length >= 6);
  const code = payload.code;
  const requestId = String(payload.request_id || "");
  const message = String(payload.message || "");
  if (code !== 0 && code !== "0") {
    const fail = { ok: false as const, code: String(code ?? response.status), message, request_id: requestId };
    logTikTok(fail.code, fail.message, fail.request_id, [...secrets, ...echoed]);
    return fail;
  }
  const ids = Array.isArray(data.advertiser_ids) ? data.advertiser_ids.map((item) => String(item)) : [];
  const scope = Array.isArray(data.scope) ? data.scope.map((item) => Number(item)).filter((item) => Number.isFinite(item)) : [];
  return {
    ok: true,
    access_token: String(data.access_token || ""),
    advertiser_ids: ids,
    scope,
    request_id: requestId,
  };
}

export function exchange(apiBase: string, appId: string, secret: string, authCode: string): Promise<TikTokOk | TikTokFail> {
  const root = apiBase.replace(/\/+$/, "");
  return callTikTok(
    `${root}/oauth2/access_token/`,
    { app_id: appId, secret, auth_code: authCode },
    [secret, authCode],
  );
}

export function revoke(apiBase: string, appId: string, secret: string, accessToken: string): Promise<TikTokOk | TikTokFail> {
  const root = apiBase.replace(/\/+$/, "");
  return callTikTok(
    `${root}/oauth2/revoke_token/`,
    { app_id: appId, secret, access_token: accessToken },
    [secret, accessToken],
    accessToken,
  );
}
