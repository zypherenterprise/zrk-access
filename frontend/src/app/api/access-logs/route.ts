import { NextResponse } from "next/server";
import { accessLogs } from "@/lib/activity-data";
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
  const result = await accessLogs({
    limit: intDefault(sp.get("limit"), 100),
    offset: intDefault(sp.get("offset"), 0),
    status: str(sp, "status") || "all",
    search: str(sp, "search"),
    cameraId,
    start: str(sp, "start"),
    end: str(sp, "end"),
    person: str(sp, "person"),
    designation: str(sp, "designation"),
    source: str(sp, "source"),
  });
  return NextResponse.json(jsonSafe(result));
}
