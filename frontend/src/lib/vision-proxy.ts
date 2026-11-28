/** Server-side calls to the Python process. The browser never sees SESSION_SECRET. */
export async function visionFetch(path: string, init?: RequestInit): Promise<Response> {
  const base = process.env.BACKEND_URL || "http://127.0.0.1:8000";
  const headers = new Headers(init?.headers);
  if (process.env.SESSION_SECRET) headers.set("x-internal-token", process.env.SESSION_SECRET);
  return fetch(base + path, { ...init, headers, cache: "no-store" });
}

export async function proxyBrowser(request: Request, path: string): Promise<Response> {
  const base = process.env.BACKEND_URL || "http://127.0.0.1:8000";
  const headers = new Headers(request.headers);
  headers.delete("host");
  const body = request.method === "GET" || request.method === "HEAD" ? undefined : await request.arrayBuffer();
  const res = await fetch(base + path + new URL(request.url).search, { method: request.method, headers, body, cache: "no-store" });
  const buf = await res.arrayBuffer();
  const out = new Headers(res.headers);
  out.delete("transfer-encoding");
  return new Response(buf, { status: res.status, headers: out });
}

/** Python restart_all_workers. A down backend must not undo the database write. */
export async function reloadCameraWorkers(): Promise<void> {
  try {
    await visionFetch("/internal/cameras/reload", { method: "POST" });
  } catch {
    /* Python may be down. */
  }
}
