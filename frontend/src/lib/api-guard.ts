import crypto from "node:crypto";
import { cookies } from "next/headers";
import { NextResponse } from "next/server";
import {
  currentSession,
  isSession,
  requirePermission,
  sessionAllows,
  type Session,
} from "@/lib/session";

const MUTATING = new Set(["POST", "PUT", "PATCH", "DELETE"]);

/** Same double-submit rule as backend/csrf.py. Auth routes are exempt. */
export async function csrfOk(request: Request): Promise<boolean> {
  const path = new URL(request.url).pathname;
  if (!MUTATING.has(request.method.toUpperCase())) return true;
  if (path.startsWith("/api/auth/")) return true;
  const jar = await cookies();
  const cookie = jar.get("vision_csrf")?.value || "";
  const header = request.headers.get("x-csrf-token") || "";
  if (!cookie || cookie.length !== header.length) return false;
  return crypto.timingSafeEqual(Buffer.from(cookie), Buffer.from(header));
}

/** Permission, then CSRF on writes. Returns the session or a response to send back. */
export async function guard(permission: string, request: Request): Promise<Session | NextResponse> {
  const session = await requirePermission(permission);
  if (!isSession(session)) return session;
  if (!(await csrfOk(request))) {
    return NextResponse.json({ detail: "CSRF check failed" }, { status: 403 });
  }
  return session;
}

/** Same as guard, but any one of `permissions` is enough (kiosk + operator paths). */
export async function guardAny(
  permissions: string[],
  request: Request,
): Promise<Session | NextResponse> {
  const session = await currentSession();
  if (!session) {
    return NextResponse.json({ detail: "Not authenticated" }, { status: 401 });
  }
  if (!permissions.some((p) => sessionAllows(session, p))) {
    return NextResponse.json(
      { detail: "Your access level does not permit this action." },
      { status: 403 },
    );
  }
  if (!(await csrfOk(request))) {
    return NextResponse.json({ detail: "CSRF check failed" }, { status: 403 });
  }
  return session;
}

export function utcNow(): string {
  return new Date().toISOString().slice(0, 19).replace("T", " ");
}
