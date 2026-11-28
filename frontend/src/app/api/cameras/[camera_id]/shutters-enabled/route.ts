import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { errorJson, parseId, setCameraShuttersEnabled } from "@/lib/vision-records";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ camera_id: string }> };

export async function PATCH(request: Request, ctx: Ctx) {
  const gate = await guard("camera.edit", request);
  if (!isSession(gate)) return gate;
  const id = parseId((await ctx.params).camera_id);
  if (id == null) return NextResponse.json({ detail: "Camera not found" }, { status: 404 });
  const body = (await request.json().catch(() => null)) as { enabled?: boolean } | null;
  if (typeof body?.enabled !== "boolean") {
    return NextResponse.json({ detail: "enabled is required" }, { status: 400 });
  }
  try {
    return NextResponse.json(await setCameraShuttersEnabled(id, body.enabled));
  } catch (err) {
    const { body: detail, status } = errorJson(err);
    return NextResponse.json(detail, { status });
  }
}
