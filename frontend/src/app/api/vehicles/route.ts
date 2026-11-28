import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { badStatus, createVehicle, listVehicles, VEHICLE_STATUSES } from "@/lib/fleet-data";
import { jsonSafe } from "@/lib/prisma";
import { isSession } from "@/lib/session";
import { str, paramsOf } from "@/lib/route-query";

export const runtime = "nodejs";

function withPhoto(row: { id?: unknown; photo_ext?: unknown }) {
  return { ...row, photo_url: row.photo_ext ? `/api/vehicles/${Number(row.id)}/photo` : "" };
}

export async function GET(request: Request) {
  const gate = await guard("fleet.view", request);
  if (!isSession(gate)) return gate;
  const sp = paramsOf(request);
  const vehicles = await listVehicles(str(sp, "search"), str(sp, "status"), str(sp, "vehicle_type"));
  return NextResponse.json(jsonSafe({ vehicles: vehicles.map(withPhoto) }));
}

export async function POST(request: Request) {
  const gate = await guard("fleet.edit", request);
  if (!isSession(gate)) return gate;
  const body = (await request.json().catch(() => null)) as Record<string, unknown> | null;
  const status = typeof body?.status === "string" && body.status ? body.status : "active";
  if (!VEHICLE_STATUSES.includes(status as (typeof VEHICLE_STATUSES)[number])) {
    return NextResponse.json({ detail: badStatus("Invalid", status, VEHICLE_STATUSES, true) }, { status: 400 });
  }
  try {
    const row = await createVehicle({
      plate_number: String(body?.plate_number || ""),
      owner_name: String(body?.owner_name || ""),
      vehicle_type: String(body?.vehicle_type || ""),
      color: String(body?.color || ""),
      status,
      notes: String(body?.notes || ""),
    });
    return NextResponse.json(jsonSafe(row));
  } catch (err) {
    if (err instanceof Error && !err.constructor.name.startsWith("Prisma")) {
      return NextResponse.json({ detail: err.message }, { status: 400 });
    }
    throw err;
  }
}
