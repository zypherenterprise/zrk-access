export function paramsOf(request: Request): URLSearchParams {
  return new URL(request.url).searchParams;
}

export function str(sp: URLSearchParams, key: string): string {
  return sp.get(key) || "";
}

export function intDefault(raw: string | null, fallback: number): number {
  if (raw == null || raw === "" || !/^-?\d+$/.test(raw)) return fallback;
  return Number(raw);
}

/** null when omitted, "bad" when present but not an integer. */
export function optInt(raw: string | null): number | null | "bad" {
  if (raw == null || raw === "") return null;
  if (!/^-?\d+$/.test(raw)) return "bad";
  return Number(raw);
}

export function pathId(raw: string): bigint | null {
  if (!/^\d+$/.test(raw)) return null;
  return BigInt(raw);
}

export function pathInt(raw: string): number | null {
  if (!/^\d+$/.test(raw)) return null;
  return Number(raw);
}

export function intList(value: unknown): number[] | null {
  if (!Array.isArray(value)) return null;
  const out: number[] = [];
  for (const item of value) {
    if (typeof item !== "number" || !Number.isInteger(item)) return null;
    out.push(item);
  }
  return out;
}

export function truthyFlag(raw: string | null): boolean {
  return ["1", "true", "yes", "on"].includes((raw || "").trim().toLowerCase());
}
