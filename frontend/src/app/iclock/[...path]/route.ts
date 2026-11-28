import { NextResponse } from "next/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type Ctx = { params: Promise<{ path: string[] }> };

const HOP = new Set(["host", "connection", "content-length", "transfer-encoding", "keep-alive"]);

/** Unauthenticated ADMS passthrough. SpeedFace readers have no session. */
async function proxyIclock(request: Request, ctx: Ctx): Promise<NextResponse> {
  const { path } = await ctx.params;
  if (path.some((seg) => seg === "." || seg === ".." || seg.includes("\\"))) {
    return new NextResponse("not found", { status: 404 });
  }
  const url = new URL(request.url);
  const base = (process.env.BACKEND_URL || "http://127.0.0.1:8000").replace(/\/$/, "");
  const target = `${base}/iclock/${path.map(encodeURIComponent).join("/")}${url.search}`;
  const headers = new Headers();
  request.headers.forEach((value, key) => {
    if (!HOP.has(key.toLowerCase())) headers.set(key, value);
  });
  const method = request.method.toUpperCase();
  const init: RequestInit = { method, headers, cache: "no-store" };
  if (method !== "GET" && method !== "HEAD") {
    const buf = Buffer.from(await request.arrayBuffer());
    if (buf.length) init.body = buf;
  }
  let upstream: Response;
  try {
    upstream = await fetch(target, init);
  } catch {
    return new NextResponse("bad gateway", { status: 502 });
  }
  const body = await upstream.arrayBuffer();
  const out = new Headers();
  const ct = upstream.headers.get("content-type");
  if (ct) out.set("content-type", ct);
  return new NextResponse(body, { status: upstream.status, headers: out });
}

export const GET = proxyIclock;
export const POST = proxyIclock;
export const PUT = proxyIclock;
export const PATCH = proxyIclock;
export const DELETE = proxyIclock;
export const HEAD = proxyIclock;
export const OPTIONS = proxyIclock;
