import { NextResponse } from "next/server";
import { listClips } from "@/lib/activity-data";
import { guard } from "@/lib/api-guard";
import { jsonSafe } from "@/lib/prisma";
import { intDefault, optInt, paramsOf, str } from "@/lib/route-query";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

export async function GET(request: Request) {
  const gate = await guard("activity.view", request);
  if (!isSession(gate)) return gate;
  const sp = paramsOf(request);
  const cameraId = optInt(sp.get("camera_id"));
  if (cameraId === "bad") return NextResponse.json({ detail: "Invalid camera_id" }, { status: 400 });
  const result = await listClips({
    limit: intDefault(sp.get("limit"), 50),
    offset: intDefault(sp.get("offset"), 0),
    cameraId,
    search: str(sp, "search"),
    person: str(sp, "person"),
    start: str(sp, "start"),
    end: str(sp, "end"),
    status: str(sp, "status") || "all",
    designation: str(sp, "designation"),
    flag: str(sp, "flag"),
  });
  return NextResponse.json(jsonSafe(result));
}
