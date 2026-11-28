import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { deleteVehicle, getVehicle, updateVehicle } from "@/lib/fleet-data";
import { deleteRosterPhoto, vehiclePhotoDir } from "@/lib/image-store";
import { jsonSafe } from "@/lib/prisma";
import { pathId } from "@/lib/route-query";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ vehicle_id: string }> };

const EDITABLE = ["plate_number", "owner_name", "vehicle_type", "color", "status", "notes"];

export async function GET(request: Request, ctx: Ctx) {
  const gate = await guard("fleet.view", request);
  if (!isSession(gate)) return gate;
  const id = pathId((await ctx.params).vehicle_id);
  if (id == null) return NextResponse.json({ detail: "Vehicle not found" }, { status: 404 });
  const vehicle = await getVehicle(id);
  if (!vehicle) return NextResponse.json({ detail: "Vehicle not found" }, { status: 404 });
  vehicle.photo_url = vehicle.photo_ext ? `/api/vehicles/${Number(id)}/photo` : "";
  return NextResponse.json(jsonSafe(vehicle));
}

export async function PATCH(request: Request, ctx: Ctx) {
  const gate = await guard("fleet.edit", request);
  if (!isSession(gate)) return gate;
  const id = pathId((await ctx.params).vehicle_id);
  if (id == null) return NextResponse.json({ detail: "Vehicle not found" }, { status: 404 });
  const body = (await request.json().catch(() => null)) as Record<string, unknown> | null;
  const fields: Record<string, unknown> = {};
  for (const key of EDITABLE) {
    if (body && Object.prototype.hasOwnProperty.call(body, key)) fields[key] = body[key];
  }
  try {
    const vehicle = await updateVehicle(id, fields);
    if (!vehicle) return NextResponse.json({ detail: "Vehicle not found" }, { status: 404 });
    return NextResponse.json(jsonSafe(vehicle));
  } catch (err) {
    if (err instanceof Error && !err.constructor.name.startsWith("Prisma")) {
      return NextResponse.json({ detail: err.message }, { status: 400 });
    }
    throw err;
  }
}

export async function DELETE(request: Request, ctx: Ctx) {
  const gate = await guard("fleet.edit", request);
  if (!isSession(gate)) return gate;
  const id = pathId((await ctx.params).vehicle_id);
  if (id == null) return NextResponse.json({ detail: "Vehicle not found" }, { status: 404 });
  const vehicle = await getVehicle(id);
  if (!vehicle) return NextResponse.json({ detail: "Vehicle not found" }, { status: 404 });
  await deleteVehicle(id);
  await deleteRosterPhoto(vehiclePhotoDir(), Number(id));
  return NextResponse.json({ success: true });
}
