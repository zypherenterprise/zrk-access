import { NextResponse } from "next/server";
import {
  clientIp,
  detail,
  issueMonitorCookie,
  lockoutResponse,
  lockedOut,
  pinConfigured,
  readJson,
  recordFail,
  settingVersion,
  validatePinFormat,
  verifyPin,
} from "@/lib/office-api";

export const runtime = "nodejs";

export async function POST(request: Request) {
  if (!(await pinConfigured())) return detail(503, "PIN gate is not configured.");
  const ip = clientIp(request);
  if (lockedOut(ip)) return lockoutResponse(ip);

  const body = await readJson(request);
  if (!body || typeof body.pin !== "string") return detail(422, "Invalid request.");
  const pin = body.pin.trim();
  if (!validatePinFormat(pin) || !(await verifyPin(pin))) {
    recordFail(ip);
    return detail(401, "Incorrect PIN");
  }
  const res = NextResponse.json({ success: true, pin_version: await settingVersion("monitor_pin_version") });
  await issueMonitorCookie(res);
  return res;
}
