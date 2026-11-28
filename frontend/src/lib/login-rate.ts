const WINDOW_MS = 15 * 60 * 1000;
const MAX_FAILS = 5;
const fails = new Map<string, number[]>();

function recent(key: string, now: number): number[] {
  const kept = (fails.get(key) || []).filter((t) => now - t < WINDOW_MS);
  fails.set(key, kept);
  return kept;
}

export function lockedOut(key: string): boolean {
  return recent(key, Date.now()).length >= MAX_FAILS;
}

export function recordFail(key: string): void {
  const now = Date.now();
  const list = recent(key, now);
  list.push(now);
  fails.set(key, list);
}

export function retryAfterSeconds(key: string): number {
  const list = recent(key, Date.now());
  if (!list.length) return 15 * 60;
  const oldest = Math.min(...list);
  return Math.max(1, Math.ceil((oldest + WINDOW_MS - Date.now()) / 1000));
}

export function clientIp(request: Request): string {
  const forwarded = request.headers.get("x-forwarded-for");
  if (forwarded) return forwarded.split(",")[0].trim();
  return "local";
}
