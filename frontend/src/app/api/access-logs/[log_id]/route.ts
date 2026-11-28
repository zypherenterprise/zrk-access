import { NextResponse } from "next/server";
import { accessLog } from "@/lib/activity-data";
import { guard } from "@/lib/api-guard";
import { jsonSafe } from "@/lib/prisma";
import { pathInt } from "@/lib/route-query";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ log_id: string }> };

export async function GET(request: Request, ctx: Ctx) {
  const gate = await guard("activity.view", request);
  if (!isSession(gate)) return gate;
  const id = pathInt((await ctx.params).log_id);
  if (id == null) return NextResponse.json({ detail: "Log entry not found" }, { status: 404 });
  const row = await accessLog(id);
  if (!row) return NextResponse.json({ detail: "Log entry not found" }, { status: 404 });
  return NextResponse.json(jsonSafe(row));
}
