/** Options for live API polling, never read from HTTP cache. */
export const LIVE_FETCH: RequestInit = {
  cache: "no-store",
  credentials: "include",
  headers: {
    "Cache-Control": "no-cache, no-store, must-revalidate",
    Pragma: "no-cache",
  },
};

export const CSRF_COOKIE = "vision_csrf";
export const CSRF_HEADER = "X-CSRF-Token";

const MUTATING = new Set(["POST", "PUT", "PATCH", "DELETE"]);

/** Read the double-submit CSRF cookie set by the backend on login. */
export function readCsrfToken(): string | null {
  if (typeof document === "undefined") return null;
  const match = document.cookie
    .split("; ")
    .find((row) => row.startsWith(`${CSRF_COOKIE}=`));
  if (!match) return null;
  return decodeURIComponent(match.split("=").slice(1).join("="));
}

function urlLooksApi(url: string): boolean {
  if (url.startsWith("/api/") || url.startsWith("/video/") || url.startsWith("/ws/")) {
    return true;
  }
  try {
    const u = new URL(url, typeof window !== "undefined" ? window.location.origin : "http://localhost");
    return (
      u.pathname.startsWith("/api/") ||
      u.pathname.startsWith("/video/") ||
      u.pathname.startsWith("/ws/")
    );
  } catch {
    return false;
  }
}

export function shouldAttachCsrf(url: string, method?: string): boolean {
  const m = (method ?? "GET").toUpperCase();
  if (!MUTATING.has(m)) return false;
  if (!urlLooksApi(url)) return false;
  if (url.includes("/api/auth/")) return false;
  return true;
}

function mergeHeaders(init?: RequestInit): Headers {
  const headers = new Headers(LIVE_FETCH.headers);
  if (init?.headers) {
    const extra = new Headers(init.headers);
    extra.forEach((value, key) => headers.set(key, value));
  }
  return headers;
}

/**
 * Same-origin API fetch with credentials + CSRF on mutating methods.
 * Prefer this over bare ``fetch`` for dashboard writes.
 */
export function apiFetch(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  const url =
    typeof input === "string"
      ? input
      : input instanceof URL
        ? input.href
        : input.url;
  const method = (init?.method ?? "GET").toUpperCase();
  const headers = mergeHeaders(init);
  if (shouldAttachCsrf(url, method)) {
    const token = readCsrfToken();
    if (token) headers.set(CSRF_HEADER, token);
  }
  return fetch(input, {
    ...LIVE_FETCH,
    ...init,
    headers,
    credentials: "include",
    cache: "no-store",
  });
}

/**
 * Patch ``window.fetch`` once so existing ``fetch(..., LIVE_FETCH)`` call
 * sites attach CSRF without a mass rewrite. Mount from the root layout.
 */
export function installCsrfFetchPatch(): () => void {
  if (typeof window === "undefined") return () => {};
  const w = window as Window & { __visionCsrfPatched?: boolean };
  if (w.__visionCsrfPatched) return () => {};
  w.__visionCsrfPatched = true;
  const original = window.fetch.bind(window);
  window.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
    const url =
      typeof input === "string"
        ? input
        : input instanceof URL
          ? input.href
          : input.url;
    const method = (
      init?.method ??
      (typeof Request !== "undefined" && input instanceof Request ? input.method : "GET")
    ).toUpperCase();
    if (!shouldAttachCsrf(url, method)) {
      return original(input, init);
    }
    const headers = new Headers(
      init?.headers ??
        (typeof Request !== "undefined" && input instanceof Request
          ? input.headers
          : undefined),
    );
    const token = readCsrfToken();
    if (token && !headers.has(CSRF_HEADER)) {
      headers.set(CSRF_HEADER, token);
    }
    return original(input, { ...init, headers, credentials: init?.credentials ?? "include" });
  };
  return () => {
    window.fetch = original;
    delete w.__visionCsrfPatched;
  };
}
