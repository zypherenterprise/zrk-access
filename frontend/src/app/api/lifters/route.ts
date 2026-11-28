import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { badStatus, createLifter, LIFTER_STATUSES, lifterZones, listLifters } from "@/lib/fleet-data";
import { jsonSafe } from "@/lib/prisma";
import { intList, paramsOf, str } from "@/lib/route-query";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

async function decorate(row: Record<string, unknown>) {
  const id = Number(row.id);
  return {
    ...row,
    zones: await lifterZones(id),
    photo_url: row.photo_ext ? `/api/lifters/${id}/photo` : "",
    qrcode_url: `/api/lifters/${id}/qrcode.png`,
  };
}

export async function GET(request: Request) {
  const gate = await guard("fleet.view", request);
  if (!isSession(gate)) return gate;
  const sp = paramsOf(request);
  const lifters = await listLifters(str(sp, "search"), str(sp, "status"), str(sp, "lifter_type"));
  return NextResponse.json(jsonSafe({ lifters: await Promise.all(lifters.map(decorate)) }));
}

export async function POST(request: Request) {
  const gate = await guard("fleet.edit", request);
  if (!isSession(gate)) return gate;
  const body = (await request.json().catch(() => null)) as Record<string, unknown> | null;
  const status = typeof body?.status === "string" && body.status ? body.status : "active";
  if (!LIFTER_STATUSES.includes(status as (typeof LIFTER_STATUSES)[number])) {
    return NextResponse.json({ detail: badStatus("Invalid", status, LIFTER_STATUSES, true) }, { status: 400 });
  }
  const zoneIds = body && Object.prototype.hasOwnProperty.call(body, "zone_ids") ? intList(body.zone_ids) : [];
  if (zoneIds == null) return NextResponse.json({ detail: "zone_ids must be a list of integers" }, { status: 400 });
  try {
    const row = await createLifter({
      name: String(body?.name || ""),
      lifter_type: String(body?.lifter_type || ""),
      status,
      notes: String(body?.notes || ""),
      zone_ids: zoneIds,
    });
    return NextResponse.json(jsonSafe(await decorate(row)));
  } catch (err) {
    if (err instanceof Error && !err.constructor.name.startsWith("Prisma")) {
      return NextResponse.json({ detail: err.message }, { status: 400 });
    }
    throw err;
  }
}
