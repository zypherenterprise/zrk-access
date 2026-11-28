import { NextResponse } from "next/server";
import { prisma } from "@/lib/prisma";
import { csrfOk } from "@/lib/api-guard";
import { currentSession, isSession } from "@/lib/session";
import {
  MIN_PASSWORD_LEN,
  detail,
  clearAdminCookie,
  getUserByEmail,
  issueUserCookie,
  passwordErrorStatus,
  primaryUserId,
  readJson,
  readUserClaims,
  setUserPassword,
  userForCookie,
  checkPassword,
} from "@/lib/office-api";

export const runtime = "nodejs";

async function consoleSession() {
  const session = await currentSession();
  if (!session) return detail(403, "Not a dashboard session.");
  if (session.role === "monitor") return detail(401, "Not authenticated");
  return session;
}

export async function PUT(request: Request) {
  const session = await consoleSession();
  if (!isSession(session)) return session;
  if (!(await csrfOk(request))) return detail(403, "CSRF check failed");
  const body = await readJson(request);
  if (!body || typeof body.current !== "string" || typeof body.new !== "string") {
    return detail(422, "Invalid request.");
  }

  if (session.role === "admin") {
    const first = await primaryUserId();
    const record = first
      ? await prisma.users.findUnique({ where: { id: first } })
      : null;
    if (!record || !checkPassword(body.current, record.password_hash)) {
      return detail(401, "Current password is incorrect.");
    }
    if (body.new.length < MIN_PASSWORD_LEN) {
      return detail(400, `Password must be at least ${MIN_PASSWORD_LEN} characters.`);
    }
    await setUserPassword(Number(record.id), body.new);
    const res = NextResponse.json({ success: true, message: "Password updated." });
    clearAdminCookie(res);
    const full = await userForCookie(record.email);
    if (full) await issueUserCookie(res, full);
    return res;
  }

  if (session.role !== "user") return detail(400, "Password change is not available.");
  if (body.new.length < MIN_PASSWORD_LEN) {
    return detail(400, `Password must be at least ${MIN_PASSWORD_LEN} characters.`);
  }
  const claims = await readUserClaims();
  const record = claims ? await getUserByEmail(claims.email) : null;
  if (!record || !checkPassword(body.current, record.password_hash)) {
    return detail(401, "Current password is incorrect.");
  }
  await setUserPassword(Number(record.id), body.new);
  const res = NextResponse.json({ success: true, message: "Password updated." });
  const full = await userForCookie(record.email);
  if (full) await issueUserCookie(res, full);
  return res;
}
