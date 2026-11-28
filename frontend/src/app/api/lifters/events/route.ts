import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { listLifterEvents } from "@/lib/fleet-data";
import { jsonSafe } from "@/lib/prisma";
import { intDefault, optInt, paramsOf, str } from "@/lib/route-query";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

export async function GET(request: Request) {
  const gate = await guard("fleet.view", request);
  if (!isSession(gate)) return gate;
  const sp = paramsOf(request);
  const cameraId = optInt(sp.get("camera_id"));
  if (cameraId === "bad") return NextResponse.json({ detail: "Invalid camera_id" }, { status: 400 });
  const result = await listLifterEvents({
    limit: Math.max(1, Math.min(intDefault(sp.get("limit"), 50), 200)),
    offset: Math.max(0, intDefault(sp.get("offset"), 0)),
    decision: str(sp, "decision"),
    search: str(sp, "search"),
    cameraId,
    start: str(sp, "start"),
    end: str(sp, "end"),
  });
  for (const item of result.items) {
    const id = Number(item.id);
    item.tag_image_url = item.tag_image ? `/api/lifters/events/${id}/tag-image` : "";
    item.scene_image_url = item.scene_image ? `/api/lifters/events/${id}/scene-image` : "";
  }
  return NextResponse.json(jsonSafe(result));
}
