import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { getLifterEvent } from "@/lib/fleet-data";
import { jsonSafe } from "@/lib/prisma";
import { pathInt } from "@/lib/route-query";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ event_id: string }> };

export async function GET(request: Request, ctx: Ctx) {
  const gate = await guard("fleet.view", request);
  if (!isSession(gate)) return gate;
  const id = pathInt((await ctx.params).event_id);
  if (id == null) return NextResponse.json({ detail: "Lifter event not found" }, { status: 404 });
  const event = await getLifterEvent(id);
  if (!event) return NextResponse.json({ detail: "Lifter event not found" }, { status: 404 });
  event.tag_image_url = event.tag_image ? `/api/lifters/events/${id}/tag-image` : "";
  event.scene_image_url = event.scene_image ? `/api/lifters/events/${id}/scene-image` : "";
  return NextResponse.json(jsonSafe(event));
}
