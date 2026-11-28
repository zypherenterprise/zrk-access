import { cookies } from "next/headers";
import { NextResponse } from "next/server";
import { expandPermissions } from "@/lib/permissions";
import { prisma } from "@/lib/prisma";
import { readSignedSession } from "@/lib/session-cookie.mjs";

/** Same cookies and itsdangerous salt as backend/auth.py. Login still issues them. */
const ADMIN_COOKIE = "vision_admin_session";
const USER_COOKIE = "vision_user_session";
const MONITOR_COOKIE = "vision_monitor_session";
const LEGACY_COOKIE = "vision_session";
const MONITOR_PERMS = ["dashboard.view", "camera.view", "employee.view"];

export type Session = {
  role: "admin" | "user" | "monitor";
  username?: string;
  userId?: number;
  permissions: string[];
};

export { readSignedSession };

async function settingInt(key: string, fallback: number): Promise<number> {
  const row = await prisma.system_settings.findUnique({ where: { key } });
  const n = Number(row?.value);
  return Number.isFinite(n) && row?.value ? n : fallback;
}

async function sessionFromToken(token: string | undefined, secret: string): Promise<Record<string, unknown> | null> {
  if (!token) return null;
  return readSignedSession(token, secret);
}

/** Admin, then user, then kiosk — the same order as backend/auth.py session_from_request. */
export async function currentSession(): Promise<Session | null> {
  const secret = process.env.SESSION_SECRET || "";
  if (!secret) return null;
  const jar = await cookies();

  const liveAdmin = await settingInt("admin_session_version", 1);
  for (const name of [ADMIN_COOKIE, LEGACY_COOKIE]) {
    const admin = await sessionFromToken(jar.get(name)?.value, secret);
    if (!admin || admin.role !== "admin") continue;
    const claimed = admin.admin_v == null ? 1 : Number(admin.admin_v);
    if (claimed === liveAdmin) {
      return { role: "admin", username: String(admin.username || ""), permissions: [] };
    }
  }

  const user = await sessionFromToken(jar.get(USER_COOKIE)?.value, secret);
  if (user && user.role === "user" && typeof user.user_id === "number") {
    const row = await prisma.users.findUnique({
      where: { id: BigInt(user.user_id) },
      select: { status: true, session_version: true, role_id: true },
    });
    if (row && row.status === "approved" && row.session_version === Number(user.sess_v)) {
      const perms = row.role_id
        ? (
            await prisma.role_permissions.findMany({
              where: { role_id: row.role_id },
              select: { permission: true },
            })
          ).map((p) => p.permission)
        : [];
      return { role: "user", userId: user.user_id, permissions: perms };
    }
  }

  const monitor =
    (await sessionFromToken(jar.get(MONITOR_COOKIE)?.value, secret)) ||
    (await sessionFromToken(jar.get(LEGACY_COOKIE)?.value, secret));
  if (monitor && monitor.role === "monitor") {
    const live = await settingInt("monitor_pin_version", 1);
    if (Number(monitor.pin_v) === live) return { role: "monitor", permissions: MONITOR_PERMS };
  }
  return null;
}

export function sessionAllows(session: Session, permission: string): boolean {
  if (session.role === "admin") return true;
  return expandPermissions(session.permissions).has(permission);
}

export async function requirePermission(permission: string): Promise<Session | NextResponse> {
  const session = await currentSession();
  if (!session) {
    return NextResponse.json({ detail: "Not authenticated" }, { status: 401 });
  }
  if (!sessionAllows(session, permission)) {
    return NextResponse.json(
      { detail: "Your access level does not permit this action." },
      { status: 403 },
    );
  }
  return session;
}

export function isSession(value: Session | NextResponse): value is Session {
  return !(value instanceof NextResponse);
}
