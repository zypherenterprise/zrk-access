import { NextResponse } from "next/server";
import { jsonSafe, prisma } from "@/lib/prisma";
import { accessPublic, detail, hrmGate, listAccessSchedules, utcNow, validateDays } from "@/lib/hrm-api";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: Request) {
  const denied = await hrmGate(request);
  if (denied) return denied;
  return NextResponse.json(jsonSafe(await listAccessSchedules()));
}

export async function POST(request: Request) {
  const denied = await hrmGate(request);
  if (denied) return denied;
  const body = (await request.json().catch(() => null)) as {
    zone_id?: number | null;
    name?: string;
    always_open?: boolean;
    days?: unknown;
    zk_tz_id?: number;
  } | null;
  const alwaysOpen = body?.always_open !== false;
  let days;
  try {
    days = validateDays(body?.days, alwaysOpen);
  } catch (err) {
    return detail(err instanceof Error ? err.message : "Invalid access hours", 400);
  }
  const zoneId = body?.zone_id ? Number(body.zone_id) : null;
  const name = ((body?.name || "Access hours").trim().slice(0, 80)) || "Access hours";
  const tz = Math.max(1, Math.min(50, Number(body?.zk_tz_id || 1) || 1));
  const now = utcNow();
  const existing = zoneId == null
    ? await prisma.hrm_access_schedules.findFirst({ where: { zone_id: null } })
    : await prisma.hrm_access_schedules.findFirst({ where: { zone_id: zoneId } });
  const data = {
    name,
    always_open: alwaysOpen ? 1 : 0,
    days_json: JSON.stringify(days),
    zk_tz_id: tz,
    updated_at: now,
  };
  const row = existing
    ? await prisma.hrm_access_schedules.update({ where: { id: existing.id }, data })
    : await prisma.hrm_access_schedules.create({
        data: { ...data, zone_id: zoneId, created_at: now },
      });
  const zone = row.zone_id
    ? await prisma.zones.findUnique({ where: { id: BigInt(row.zone_id) }, select: { name: true } })
    : null;
  return NextResponse.json(jsonSafe({
    schedule: accessPublic(row, zone?.name ?? null),
    push: null,
  }));
}
