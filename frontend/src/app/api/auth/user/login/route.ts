import { NextResponse } from "next/server";
import {
  INACTIVE_MESSAGE,
  checkPassword,
  clientIp,
  detail,
  getUserByEmail,
  issueUserCookie,
  lockoutResponse,
  lockedOut,
  loginBucket,
  normalizeEmail,
  readJson,
  recordFail,
  touchLogin,
} from "@/lib/office-api";

export const runtime = "nodejs";

export async function POST(request: Request) {
  const ip = clientIp(request);
  const bucket = loginBucket(ip);
  if (lockedOut(bucket)) return lockoutResponse(bucket);

  const body = await readJson(request);
  if (!body || typeof body.email !== "string" || typeof body.password !== "string") {
    return detail(422, "Invalid request.");
  }
  const email = normalizeEmail(body.email);
  const record = await getUserByEmail(email);
  const ok = record != null && checkPassword(body.password, record.password_hash);
  if (!ok) {
    recordFail(bucket);
    return detail(401, "Incorrect email or password.");
  }
  if (record.status !== "approved") return detail(403, INACTIVE_MESSAGE);

  await touchLogin(Number(record.id));
  const res = NextResponse.json({
    success: true,
    name: record.name,
    email: record.email,
    bundle: record.bundle,
  });
  await issueUserCookie(res, record);
  return res;
}
