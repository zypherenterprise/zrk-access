import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import {
  detail,
  getSettingUpdatedAt,
  pinConfigured,
  readJson,
  updateMonitorPin,
  validatePinFormat,
} from "@/lib/office-api";

export const runtime = "nodejs";

export async function GET(request: Request) {
  const gate = await guard("settings.view", request);
  if (!isSession(gate)) return gate;
  return NextResponse.json({
    configured: await pinConfigured(),
    updated_at: await getSettingUpdatedAt("monitor_pin_hash"),
  });
}

export async function PUT(request: Request) {
  const gate = await guard("settings.edit", request);
  if (!isSession(gate)) return gate;
  const body = await readJson(request);
  if (!body || typeof body.pin !== "string" || typeof body.confirm_pin !== "string") {
    return detail(422, "Invalid request.");
  }
  const pin = body.pin.trim();
  const confirm = body.confirm_pin.trim();
  if (pin !== confirm) return detail(400, "PIN and confirmation do not match.");
  if (!validatePinFormat(pin)) return detail(400, "PIN must be 4\u20136 digits.");
  const pinVersion = await updateMonitorPin(pin);
  return NextResponse.json({
    success: true,
    message: "Monitor PIN updated.",
    pin_version: pinVersion,
  });
}
