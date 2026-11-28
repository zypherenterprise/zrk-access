import fs from "node:fs";
import { NextResponse } from "next/server";
import { csrfOk } from "@/lib/api-guard";
import { currentSession, isSession } from "@/lib/session";
import {
  PRIMARY_LOCKED,
  detail,
  findAvatar,
  isPrimaryUser,
  proxyBackend,
  readUserClaims,
  safeComponent,
  setSetting,
  setUserAvatarExt,
} from "@/lib/office-api";

export const runtime = "nodejs";

async function consoleSession() {
  const session = await currentSession();
  if (!session) return detail(403, "Not a dashboard session.");
  if (session.role === "monitor") return detail(401, "Not authenticated");
  return session;
}

async function lockedAccount(session: { role: string }) {
  if (session.role === "admin") return true;
  const claims = await readUserClaims();
  return Boolean(claims && await isPrimaryUser(claims.user_id));
}

export async function POST(request: Request) {
  const session = await consoleSession();
  if (!isSession(session)) return session;
  if (!(await csrfOk(request))) return detail(403, "CSRF check failed");
  if (await lockedAccount(session)) return detail(400, PRIMARY_LOCKED);
  return proxyBackend(request, "/api/profile/avatar");
}

export async function DELETE(request: Request) {
  const session = await consoleSession();
  if (!isSession(session)) return session;
  if (!(await csrfOk(request))) return detail(403, "CSRF check failed");
  if (await lockedAccount(session)) return detail(400, PRIMARY_LOCKED);
  const slug = session.role === "admin" ? "admin" : "";
  let resolved = slug;
  if (session.role !== "admin") {
    const claims = await readUserClaims();
    if (!claims) return detail(403, "Not a dashboard session.");
    resolved = `u${claims.user_id}`;
  }
  if (!safeComponent(resolved)) return detail(403, "Not a dashboard session.");
  const existing = findAvatar(resolved);
  if (existing) {
    try {
      fs.unlinkSync(existing);
    } catch {
      /* same as Python: ignore OSError */
    }
  }
  if (session.role === "admin") await setSetting("admin_avatar_ext", "");
  else {
    const claims = await readUserClaims();
    if (claims) await setUserAvatarExt(claims.user_id, "");
  }
  return NextResponse.json({ success: true });
}
