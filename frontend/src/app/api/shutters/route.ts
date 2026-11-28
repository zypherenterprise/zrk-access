import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { createShutter, errorJson, listShutters } from "@/lib/vision-records";

export const runtime = "nodejs";

export async function GET(request: Request) {
  const gate = await guard("activity.view", request);
  if (!isSession(gate)) return gate;
  const raw = new URL(request.url).searchParams.get("camera_id");
  const cameraId = raw == null || raw === "" ? null : Number(raw);
  if (cameraId != null && !Number.isInteger(cameraId)) {
    return NextResponse.json({ detail: "Invalid camera_id" }, { status: 400 });
  }
  return NextResponse.json(await listShutters(cameraId));
}

export async function POST(request: Request) {
  const gate = await guard("camera.edit", request);
  if (!isSession(gate)) return gate;
  const body = (await request.json().catch(() => ({}))) as Record<string, unknown>;
  try {
    return NextResponse.json(await createShutter(body));
  } catch (err) {
    const { body: detail, status } = errorJson(err);
    return NextResponse.json(detail, { status });
  }
}
