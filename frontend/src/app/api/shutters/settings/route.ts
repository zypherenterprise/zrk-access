import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { errorJson, saveShutterSettings, shutterSettings } from "@/lib/vision-records";

export const runtime = "nodejs";

export async function GET(request: Request) {
  const gate = await guard("activity.view", request);
  if (!isSession(gate)) return gate;
  return NextResponse.json(await shutterSettings());
}

export async function PUT(request: Request) {
  const gate = await guard("camera.edit", request);
  if (!isSession(gate)) return gate;
  const body = (await request.json().catch(() => ({}))) as Record<string, unknown>;
  try {
    return NextResponse.json(await saveShutterSettings(body));
  } catch (err) {
    const { body: detail, status } = errorJson(err);
    return NextResponse.json(detail, { status });
  }
}
