import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { reloadCameraWorkers } from "@/lib/vision-proxy";
import { deleteCamera, errorJson, parseId, updateCamera } from "@/lib/vision-records";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ camera_id: string }> };

export async function PATCH(request: Request, ctx: Ctx) {
  const gate = await guard("camera.edit", request);
  if (!isSession(gate)) return gate;
  const id = parseId((await ctx.params).camera_id);
  if (id == null) return NextResponse.json({ detail: "Camera not found" }, { status: 404 });
  const body = (await request.json().catch(() => ({}))) as Record<string, unknown>;
  try {
    const cam = await updateCamera(id, body);
    await reloadCameraWorkers();
    return NextResponse.json(cam);
  } catch (err) {
    const { body: detail, status } = errorJson(err);
    return NextResponse.json(detail, { status });
  }
}

export async function DELETE(request: Request, ctx: Ctx) {
  const gate = await guard("camera.delete", request);
  if (!isSession(gate)) return gate;
  const id = parseId((await ctx.params).camera_id);
  if (id == null) return NextResponse.json({ detail: "Camera not found" }, { status: 404 });
  try {
    const result = await deleteCamera(id);
    await reloadCameraWorkers();
    return NextResponse.json(result);
  } catch (err) {
    const { body: detail, status } = errorJson(err);
    return NextResponse.json(detail, { status });
  }
}
