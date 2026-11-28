import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { jsonSafe, prisma } from "@/lib/prisma";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ zone_id: string }> };

function zoneId(raw: string): bigint | null {
  if (!/^\d+$/.test(raw)) return null;
  return BigInt(raw);
}

export async function PATCH(request: Request, ctx: Ctx) {
  const gate = await guard("settings.edit", request);
  if (!isSession(gate)) return gate;
  const id = zoneId((await ctx.params).zone_id);
  if (id == null) return NextResponse.json({ detail: "Zone not found" }, { status: 404 });
  const body = (await request.json().catch(() => null)) as { name?: string; description?: string } | null;
  const data: { name?: string; description?: string } = {};
  if (typeof body?.name === "string") data.name = body.name.trim();
  if (typeof body?.description === "string") data.description = body.description.trim();
  if (!Object.keys(data).length) return NextResponse.json({ detail: "Zone not found" }, { status: 404 });
  try {
    const zone = await prisma.zones.update({ where: { id }, data });
    return NextResponse.json(jsonSafe(zone));
  } catch {
    return NextResponse.json({ detail: "Zone not found" }, { status: 404 });
  }
}

export async function DELETE(request: Request, ctx: Ctx) {
  const gate = await guard("settings.edit", request);
  if (!isSession(gate)) return gate;
  const id = zoneId((await ctx.params).zone_id);
  if (id == null) return NextResponse.json({ detail: "Zone not found" }, { status: 404 });
  const zoneIdNum = Number(id);
  await prisma.$transaction([
    prisma.employee_zones.deleteMany({ where: { zone_id: zoneIdNum } }),
    prisma.lifter_zones.deleteMany({ where: { zone_id: zoneIdNum } }),
    prisma.cameras.updateMany({ where: { zone_id: zoneIdNum }, data: { zone_id: null, zone_name: "" } }),
    prisma.hrm_devices.updateMany({ where: { zone_id: zoneIdNum }, data: { zone_id: null } }),
    prisma.access_points.updateMany({ where: { zone_id: zoneIdNum }, data: { zone_id: null } }),
    prisma.hrm_shift_windows.deleteMany({ where: { zone_id: zoneIdNum } }),
    prisma.hrm_access_schedules.deleteMany({ where: { zone_id: zoneIdNum } }),
    prisma.zones.deleteMany({ where: { id } }),
  ]);
  return NextResponse.json({ success: true });
}
