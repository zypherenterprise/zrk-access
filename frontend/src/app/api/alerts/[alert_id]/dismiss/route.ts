import { NextResponse } from "next/server";
import { dismissAlert } from "@/lib/activity-data";
import { guard } from "@/lib/api-guard";
import { pathId } from "@/lib/route-query";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ alert_id: string }> };

export async function POST(request: Request, ctx: Ctx) {
  const gate = await guard("activity.edit", request);
  if (!isSession(gate)) return gate;
  const id = pathId((await ctx.params).alert_id);
  if (id != null) await dismissAlert(id);
  return NextResponse.json({ success: true });
}
