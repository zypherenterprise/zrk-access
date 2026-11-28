import { NextRequest, NextResponse } from "next/server";
import { canAccessRoute, landingRouteFor } from "@/lib/permissions";

/**
 * Edge route guard.
 *
 * IMPORTANT, what this can and cannot do. Session cookies are httpOnly AND
 * signed with SESSION_SECRET, which this Next.js process does not hold. So the
 * proxy can only observe that a cookie *exists*; it cannot verify it, and it
 * cannot read the bundle out of it. For route scoping it therefore reads
 * `vision_ui`, a deliberately non-httpOnly companion cookie the backend writes
 * at login.
 *
 *   ! `vision_ui` IS A UX HINT, NOT A BOUNDARY. It is user-editable by design.
 *     Forging it gets you a page whose every API call then 403s, because the
 *     real check is the path map in backend/permissions.py. This is spelled out
 *     because this repo was previously bitten by a frontend cookie that looked
 *     like a boundary (the literal string "1").
 *
 * The authoritative client-side guard is DashboardShell, which holds a verified
 * identity from GET /api/auth/me. This exists so an out-of-bundle URL redirects
 * before the shell even loads, not as the thing that keeps anyone out.
 */

const ADMIN_COOKIE = "vision_admin_session";
const USER_COOKIE  = "vision_user_session";
const UI_HINT      = "vision_ui";

export function proxy(request: NextRequest) {
  const cookies = request.cookies;
  const isAdmin = Boolean(cookies.get(ADMIN_COOKIE)?.value);
  const isUser  = Boolean(cookies.get(USER_COOKIE)?.value);

  const hint = cookies.get(UI_HINT)?.value ?? "";

  if (!isAdmin && !isUser) {
    const login = new URL("/", request.url);
    login.searchParams.set("next", request.nextUrl.pathname);
    return NextResponse.redirect(login);
  }

  // Admin sessions clear every route; only user sessions need scoping.
  if (isAdmin) return NextResponse.next();

  const access = hint || "";
  if (!canAccessRoute(access, request.nextUrl.pathname)) {
    return NextResponse.redirect(new URL(landingRouteFor(access), request.url));
  }

  return NextResponse.next();
}

export const config = {
  // /monitor is intentionally NOT listed here, it is a public kiosk route
  // behind its own PIN gate (see AccessGate).
  matcher: [
    "/dashboard",
    "/dashboard/:path*",
    "/cameras/:path*",
    "/hardware/:path*",
    "/hrm/:path*",
    "/employees/:path*",
    "/vehicles/:path*",
    "/lifters/:path*",
    "/access-logs/:path*",
    "/alerts/:path*",
    "/activity",
    "/activity/:path*",
    "/users",
    "/users/:path*",
    "/roles",
  ],
};
