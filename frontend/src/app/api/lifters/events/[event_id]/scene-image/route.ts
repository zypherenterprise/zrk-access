import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { getLifterEvent } from "@/lib/fleet-data";
import { imageResponse, MEDIA_CACHE, resolveBackendFile } from "@/lib/image-store";
import { intDefault, paramsOf, pathInt } from "@/lib/route-query";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ event_id: string }> };

export async function GET(request: Request, ctx: Ctx) {
  const gate = await guard("fleet.view", request);
  if (!isSession(gate)) return gate;
  const id = pathInt((await ctx.params).event_id);
  const event = id == null ? null : await getLifterEvent(id);
  const stored = event ? String(event.scene_image || "") : "";
  if (!stored) return NextResponse.json({ detail: "No scene image for this event" }, { status: 404 });
  const file = await resolveBackendFile(stored);
  if (!file) return NextResponse.json({ detail: "Image file missing" }, { status: 404 });
  const width = intDefault(paramsOf(request).get("w"), 0);
  return imageResponse(file, width > 0 ? width : 0, MEDIA_CACHE);
}
