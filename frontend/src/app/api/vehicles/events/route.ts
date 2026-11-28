import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { listVehicleEvents } from "@/lib/fleet-data";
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
  const limit = Math.max(1, Math.min(intDefault(sp.get("limit"), 50), 200));
  const offset = Math.max(0, intDefault(sp.get("offset"), 0));
  const result = await listVehicleEvents({
    limit,
    offset,
    decision: str(sp, "decision"),
    search: str(sp, "search"),
    cameraId,
    start: str(sp, "start"),
    end: str(sp, "end"),
  });
  for (const item of result.items) {
    const id = Number(item.id);
    item.plate_image_url = item.plate_image ? `/api/vehicles/events/${id}/plate-image` : "";
    item.scene_image_url = item.scene_image ? `/api/vehicles/events/${id}/scene-image` : "";
  }
  return NextResponse.json(jsonSafe(result));
}
