import { NextResponse } from "next/server";
import { csrfOk } from "@/lib/api-guard";
import { currentSession } from "@/lib/session";
import {
  PRIMARY_LOCKED,
  detail,
  issueUserCookie,
  passwordErrorStatus,
  readJson,
  readUserClaims,
  setUserEmail,
  userForCookie,
} from "@/lib/office-api";

export const runtime = "nodejs";

export async function PUT(request: Request) {
  const session = await currentSession();
  if (!session || session.role === "monitor") return detail(401, "Not authenticated");
  if (session.role !== "user") return detail(403, "Sign in again to change your email.");
  if (!(await csrfOk(request))) return detail(403, "CSRF check failed");
  const claims = await readUserClaims();
  if (!claims) return detail(403, "Not a dashboard session.");
  const body = await readJson(request);
  if (!body || typeof body.current_password !== "string" || typeof body.email !== "string") {
    return detail(422, "Invalid request.");
  }
  let email: string;
  try {
    email = await setUserEmail(claims.user_id, body.current_password, body.email);
  } catch (err) {
    const message = err instanceof Error ? err.message : "Could not update email.";
    if (message === PRIMARY_LOCKED) return detail(400, message);
    return detail(passwordErrorStatus(message), message);
  }
  const res = NextResponse.json({ success: true, email, message: "Email updated." });
  const full = await userForCookie(email);
  if (full) await issueUserCookie(res, full);
  return res;
}
