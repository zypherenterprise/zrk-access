import { NextResponse } from "next/server";
import { chartRange, dailyChart } from "@/lib/activity-data";
import { guard } from "@/lib/api-guard";
import { jsonSafe } from "@/lib/prisma";
import { intDefault, optInt, paramsOf, str } from "@/lib/route-query";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

export async function GET(request: Request) {
  const gate = await guard("activity.view", request);
  if (!isSession(gate)) return gate;
  const sp = paramsOf(request);
  const start = str(sp, "start");
  const end = str(sp, "end");
  if (start || end) {
    const bucket = optInt(sp.get("bucket_minutes"));
    if (bucket === "bad") return NextResponse.json({ detail: "Invalid bucket_minutes" }, { status: 400 });
    const data = await chartRange(start, end, str(sp, "granularity") || "day", bucket);
    return NextResponse.json(jsonSafe({ data }));
  }
  const days = intDefault(sp.get("days"), 30);
  return NextResponse.json(jsonSafe({ data: await dailyChart(days) }));
}
