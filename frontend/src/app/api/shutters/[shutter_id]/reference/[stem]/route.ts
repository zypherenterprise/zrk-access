import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { proxyBrowser } from "@/lib/vision-proxy";
import { parseId } from "@/lib/vision-records";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ shutter_id: string; stem: string }> };

export async function DELETE(request: Request, ctx: Ctx) {
  const gate = await guard("camera.delete", request);
  if (!isSession(gate)) return gate;
  const { shutter_id, stem } = await ctx.params;
  const id = parseId(shutter_id);
  if (id == null) return NextResponse.json({ detail: "Shutter not found" }, { status: 404 });
  return proxyBrowser(request, `/api/shutters/${id}/reference/${encodeURIComponent(stem)}`);
}
