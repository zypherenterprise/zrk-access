import { NextResponse } from "next/server";
import { alerts, countAlerts } from "@/lib/activity-data";
import { guard } from "@/lib/api-guard";
import { jsonSafe } from "@/lib/prisma";
import { intDefault, paramsOf, truthyFlag } from "@/lib/route-query";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

export async function GET(request: Request) {
  const gate = await guard("activity.view", request);
  if (!isSession(gate)) return gate;
  const sp = paramsOf(request);
  const dismissed = truthyFlag(sp.get("dismissed"));
  const limit = Math.max(1, Math.min(intDefault(sp.get("limit"), 200), 500));
  const offset = Math.max(0, intDefault(sp.get("offset"), 0));
  const [rows, total] = await Promise.all([
    alerts(dismissed, limit, offset),
    countAlerts(dismissed),
  ]);
  return NextResponse.json(jsonSafe({ alerts: rows, total }));
}
