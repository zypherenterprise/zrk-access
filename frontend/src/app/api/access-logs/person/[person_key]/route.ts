import { NextResponse } from "next/server";
import { personHistory } from "@/lib/activity-data";
import { guard } from "@/lib/api-guard";
import { jsonSafe } from "@/lib/prisma";
import { intDefault, paramsOf, str } from "@/lib/route-query";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ person_key: string }> };

export async function GET(request: Request, ctx: Ctx) {
  const gate = await guard("activity.view", request);
  if (!isSession(gate)) return gate;
  const sp = paramsOf(request);
  const result = await personHistory({
    personKey: (await ctx.params).person_key,
    limit: intDefault(sp.get("limit"), 100),
    offset: intDefault(sp.get("offset"), 0),
    start: str(sp, "start"),
    end: str(sp, "end"),
  });
  return NextResponse.json(jsonSafe(result));
}
