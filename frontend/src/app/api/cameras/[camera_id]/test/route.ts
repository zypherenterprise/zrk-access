import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { proxyBrowser } from "@/lib/vision-proxy";
import { parseId } from "@/lib/vision-records";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ camera_id: string }> };

export async function GET(request: Request, ctx: Ctx) {
  const gate = await guard("camera.view", request);
  if (!isSession(gate)) return gate;
  const id = parseId((await ctx.params).camera_id);
  if (id == null) return NextResponse.json({ detail: "Camera not found" }, { status: 404 });
  return proxyBrowser(request, `/api/cameras/${id}/test`);
}
