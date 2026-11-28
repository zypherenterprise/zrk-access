import { NextResponse } from "next/server";
import { jsonSafe } from "@/lib/prisma";
import { attendancePayload, detail, hrmPeopleGate, intParam, localDateString, validDate } from "@/lib/hrm-api";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: Request) {
  const denied = await hrmPeopleGate(request);
  if (denied) return denied;
  const url = new URL(request.url);
  const zoneId = intParam(url.searchParams.get("zone_id"));
  if (zoneId == null) return detail("zone_id is required", 400);
  const dateRaw = url.searchParams.get("date");
  const dateStr = dateRaw && dateRaw.length ? dateRaw : localDateString();
  if (!validDate(dateStr)) return detail("date must be YYYY-MM-DD", 400);
  return NextResponse.json(jsonSafe(await attendancePayload(zoneId, dateStr)));
}
