import { NextResponse } from "next/server";
import { dashboardStats } from "@/lib/activity-data";
import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

export async function GET(request: Request) {
  const gate = await guard("dashboard.view", request);
  if (!isSession(gate)) return gate;
  return NextResponse.json(await dashboardStats());
}
