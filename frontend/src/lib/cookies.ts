import crypto from "node:crypto";
import { NextResponse } from "next/server";
import { signSession } from "@/lib/session-cookie.mjs";

const MAX_AGE = 30 * 24 * 3600;

function secureCookie(): boolean {
  return ["1", "true", "yes"].includes((process.env.COOKIE_SECURE || "").toLowerCase());
}

export function setCookie(
  response: NextResponse,
  name: string,
  value: string,
  httpOnly: boolean,
): void {
  response.cookies.set(name, value, {
    httpOnly,
    secure: secureCookie(),
    sameSite: "lax",
    path: "/",
    maxAge: MAX_AGE,
  });
}

export function clearCookie(response: NextResponse, name: string, httpOnly: boolean): void {
  response.cookies.set(name, "", {
    httpOnly,
    secure: secureCookie(),
    sameSite: "lax",
    path: "/",
    maxAge: 0,
  });
}

export function ensureCsrf(response: NextResponse, existing: string | undefined): void {
  if (existing) return;
  setCookie(response, "vision_csrf", crypto.randomBytes(32).toString("hex"), false);
}

export function issueAdminCookie(
  response: NextResponse,
  username: string,
  adminVersion: number,
  secret: string,
): void {
  setCookie(
    response,
    "vision_admin_session",
    signSession(
      { authenticated: true, role: "admin", username, admin_v: adminVersion },
      secret,
    ),
    true,
  );
  setCookie(response, "vision_ui", "admin", false);
  ensureCsrf(response, undefined);
}

export function issueMonitorCookie(response: NextResponse, pinVersion: number, secret: string): void {
  setCookie(
    response,
    "vision_monitor_session",
    signSession({ authenticated: true, role: "monitor", pin_v: pinVersion }, secret),
    true,
  );
  ensureCsrf(response, undefined);
}

export function issueUserCookie(
  response: NextResponse,
  user: { id: number; email: string; bundle: string; session_version: number },
  permissions: string[],
  secret: string,
): void {
  setCookie(
    response,
    "vision_user_session",
    signSession(
      {
        authenticated: true,
        role: "user",
        user_id: user.id,
        email: user.email,
        bundle: user.bundle,
        sess_v: user.session_version,
      },
      secret,
    ),
    true,
  );
  setCookie(response, "vision_ui", permissions.length ? [...permissions].sort().join(",") : "none", false);
  ensureCsrf(response, undefined);
}

export function sessionSecret(): string {
  return process.env.SESSION_SECRET || "";
}
