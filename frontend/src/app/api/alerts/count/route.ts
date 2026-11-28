import { NextResponse } from "next/server";
import { countAlerts } from "@/lib/activity-data";
import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

const TTL_MS = 5000;
let cached: { at: number; count: number } = { at: 0, count: 0 };

export async function GET(request: Request) {
  const gate = await guard("activity.view", request);
  if (!isSession(gate)) return gate;
  const now = Date.now();
  if (now - cached.at < TTL_MS) return NextResponse.json({ count: cached.count });
  const count = await countAlerts(false);
  cached = { at: now, count };
  return NextResponse.json({ count });
}
