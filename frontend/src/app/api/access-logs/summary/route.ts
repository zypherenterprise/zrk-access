import { NextResponse } from "next/server";
import { rangeSummary } from "@/lib/activity-data";
import { guard } from "@/lib/api-guard";
import { paramsOf, str } from "@/lib/route-query";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

export async function GET(request: Request) {
  const gate = await guard("activity.view", request);
  if (!isSession(gate)) return gate;
  const sp = paramsOf(request);
  return NextResponse.json(await rangeSummary(str(sp, "start"), str(sp, "end")));
}
