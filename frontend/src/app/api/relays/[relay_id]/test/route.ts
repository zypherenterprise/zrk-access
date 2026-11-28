import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { proxyBrowser } from "@/lib/vision-proxy";
import { parseId } from "@/lib/vision-records";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ relay_id: string }> };

export async function POST(request: Request, ctx: Ctx) {
  const gate = await guard("hardware.control", request);
  if (!isSession(gate)) return gate;
  const id = parseId((await ctx.params).relay_id);
  if (id == null) return NextResponse.json({ detail: "Relay not found" }, { status: 404 });
  return proxyBrowser(request, `/api/relays/${id}/test`);
}
