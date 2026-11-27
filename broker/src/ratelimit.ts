import type { RateLimitBinding } from "./env";

const hits = new Map<string, number[]>();

export function resetMemoryLimits(): void {
  hits.clear();
}

export function memoryAllow(bucket: string, key: string, limit: number, windowMs: number, now = Date.now()): boolean {
  const id = `${bucket}\0${key.slice(0, 200)}`;
  const start = now - windowMs;
  const recent = (hits.get(id) || []).filter((stamp) => stamp > start);
  if (recent.length >= limit) {
    hits.set(id, recent);
    return false;
  }
  recent.push(now);
  hits.set(id, recent);
  return true;
}

export async function allow(
  binding: RateLimitBinding | undefined,
  bucket: string,
  key: string,
  limit: number,
  periodSec: number,
): Promise<boolean> {
  if (binding && typeof binding.limit === "function") {
    const result = await binding.limit({ key: key.slice(0, 200) });
    return !!result?.success;
  }
  return memoryAllow(bucket, key, limit, periodSec * 1000);
}
