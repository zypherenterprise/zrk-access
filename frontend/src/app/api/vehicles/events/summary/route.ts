import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { vehicleEventSummary } from "@/lib/fleet-data";
import { intDefault, paramsOf } from "@/lib/route-query";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

export async function GET(request: Request) {
  const gate = await guard("fleet.view", request);
  if (!isSession(gate)) return gate;
  const hours = Math.max(1, Math.min(intDefault(paramsOf(request).get("hours"), 24), 24 * 30));
  return NextResponse.json(await vehicleEventSummary(hours));
}
