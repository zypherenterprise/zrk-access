import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { deleteShutter, errorJson, parseId, updateShutter } from "@/lib/vision-records";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ shutter_id: string }> };

export async function PATCH(request: Request, ctx: Ctx) {
  const gate = await guard("camera.edit", request);
  if (!isSession(gate)) return gate;
  const id = parseId((await ctx.params).shutter_id);
  if (id == null) return NextResponse.json({ detail: "Shutter not found" }, { status: 404 });
  const body = (await request.json().catch(() => ({}))) as Record<string, unknown>;
  try {
    return NextResponse.json(await updateShutter(id, body));
  } catch (err) {
    const { body: detail, status } = errorJson(err);
    return NextResponse.json(detail, { status });
  }
}

export async function DELETE(request: Request, ctx: Ctx) {
  const gate = await guard("camera.delete", request);
  if (!isSession(gate)) return gate;
  const id = parseId((await ctx.params).shutter_id);
  if (id == null) return NextResponse.json({ detail: "Shutter not found" }, { status: 404 });
  try {
    return NextResponse.json(await deleteShutter(id));
  } catch (err) {
    const { body: detail, status } = errorJson(err);
    return NextResponse.json(detail, { status });
  }
}
