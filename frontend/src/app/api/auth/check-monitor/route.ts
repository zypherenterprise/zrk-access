import { NextResponse } from "next/server";
import { cookies } from "next/headers";
import { currentSession, readSignedSession } from "@/lib/session";
import { MONITOR_COOKIE, LEGACY_COOKIE, detail, ensureCsrf } from "@/lib/office-api";

export const runtime = "nodejs";

export async function GET() {
  const session = await currentSession();
  if (!session || session.role !== "monitor") return detail(401, "Not authenticated");
  const secret = (process.env.SESSION_SECRET || "").trim();
  const jar = await cookies();
  let pinVersion: unknown = null;
  for (const name of [MONITOR_COOKIE, LEGACY_COOKIE]) {
    const data = secret ? readSignedSession(jar.get(name)?.value, secret) : null;
    if (data && data.role === "monitor") {
      pinVersion = data.pin_v ?? null;
      break;
    }
  }
  const res = NextResponse.json({
    authenticated: true,
    role: "monitor",
    pin_version: pinVersion,
  });
  await ensureCsrf(res);
  return res;
}
