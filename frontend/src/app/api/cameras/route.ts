import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { reloadCameraWorkers } from "@/lib/vision-proxy";
import { createCamera, errorJson, listCameras } from "@/lib/vision-records";

export const runtime = "nodejs";

export async function GET(request: Request) {
  const gate = await guard("camera.view", request);
  if (!isSession(gate)) return gate;
  return NextResponse.json(await listCameras());
}

export async function POST(request: Request) {
  const gate = await guard("camera.edit", request);
  if (!isSession(gate)) return gate;
  const body = (await request.json().catch(() => ({}))) as Record<string, unknown>;
  try {
    const cam = await createCamera(body);
    await reloadCameraWorkers();
    return NextResponse.json(cam);
  } catch (err) {
    const { body: detail, status } = errorJson(err);
    return NextResponse.json(detail, { status });
  }
}
