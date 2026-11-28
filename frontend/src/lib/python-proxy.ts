/** Forward a guarded request to the Python backend. Captioning and clip bytes stay there. */
export async function proxyPython(request: Request): Promise<Response> {
  const incoming = new URL(request.url);
  const base = process.env.BACKEND_URL || "http://127.0.0.1:8000";
  const target = new URL(incoming.pathname + incoming.search, base);
  const headers = new Headers();
  for (const name of ["cookie", "x-csrf-token", "content-type", "accept"]) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }
  const method = request.method.toUpperCase();
  const body = method === "GET" || method === "HEAD" ? undefined : await request.arrayBuffer();
  let upstream: Response;
  try {
    upstream = await fetch(target, { method, headers, body, redirect: "manual" });
  } catch {
    return Response.json({ detail: "Backend unavailable" }, { status: 502 });
  }
  const out = new Headers();
  for (const name of ["content-type", "cache-control", "content-disposition", "content-length"]) {
    const value = upstream.headers.get(name);
    if (value) out.set(name, value);
  }
  return new Response(upstream.body, { status: upstream.status, headers: out });
}
