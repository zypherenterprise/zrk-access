import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { reloadCameraWorkers } from "@/lib/vision-proxy";
import { deleteRelay, errorJson, getRelay, parseId, updateRelay } from "@/lib/vision-records";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ relay_id: string }> };

export async function GET(request: Request, ctx: Ctx) {
  const gate = await guard("hardware.view", request);
  if (!isSession(gate)) return gate;
  const id = parseId((await ctx.params).relay_id);
  if (id == null) return NextResponse.json({ detail: "Relay not found" }, { status: 404 });
  try {
    return NextResponse.json(await getRelay(id));
  } catch (err) {
    const { body: detail, status } = errorJson(err);
    return NextResponse.json(detail, { status });
  }
}

export async function PATCH(request: Request, ctx: Ctx) {
  const gate = await guard("hardware.control", request);
  if (!isSession(gate)) return gate;
  const id = parseId((await ctx.params).relay_id);
  if (id == null) return NextResponse.json({ detail: "Relay not found" }, { status: 404 });
  const body = (await request.json().catch(() => ({}))) as Record<string, unknown>;
  try {
    return NextResponse.json(await updateRelay(id, body));
  } catch (err) {
    const { body: detail, status } = errorJson(err);
    return NextResponse.json(detail, { status });
  }
}

export async function DELETE(request: Request, ctx: Ctx) {
  const gate = await guard("hardware.control", request);
  if (!isSession(gate)) return gate;
  const id = parseId((await ctx.params).relay_id);
  if (id == null) return NextResponse.json({ detail: "Relay not found" }, { status: 404 });
  try {
    const result = await deleteRelay(id);
    await reloadCameraWorkers();
    return NextResponse.json(result);
  } catch (err) {
    const { body: detail, status } = errorJson(err);
    return NextResponse.json(detail, { status });
  }
}
