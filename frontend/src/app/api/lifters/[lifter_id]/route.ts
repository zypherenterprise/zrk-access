import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { deleteLifter, getLifter, lifterZones, setLifterZones, updateLifter } from "@/lib/fleet-data";
import { deleteRosterPhoto, lifterPhotoDir } from "@/lib/image-store";
import { jsonSafe } from "@/lib/prisma";
import { intList, pathId } from "@/lib/route-query";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ lifter_id: string }> };

const EDITABLE = ["name", "lifter_type", "status", "notes"];

async function decorate(row: Record<string, unknown>) {
  const id = Number(row.id);
  return {
    ...row,
    zones: await lifterZones(id),
    photo_url: row.photo_ext ? `/api/lifters/${id}/photo` : "",
    qrcode_url: `/api/lifters/${id}/qrcode.png`,
  };
}

export async function GET(request: Request, ctx: Ctx) {
  const gate = await guard("fleet.view", request);
  if (!isSession(gate)) return gate;
  const id = pathId((await ctx.params).lifter_id);
  if (id == null) return NextResponse.json({ detail: "Lifter not found" }, { status: 404 });
  const lifter = await getLifter(id);
  if (!lifter) return NextResponse.json({ detail: "Lifter not found" }, { status: 404 });
  return NextResponse.json(jsonSafe(await decorate(lifter)));
}

export async function PATCH(request: Request, ctx: Ctx) {
  const gate = await guard("fleet.edit", request);
  if (!isSession(gate)) return gate;
  const id = pathId((await ctx.params).lifter_id);
  if (id == null) return NextResponse.json({ detail: "Lifter not found" }, { status: 404 });
  const body = (await request.json().catch(() => null)) as Record<string, unknown> | null;
  const fields: Record<string, unknown> = {};
  for (const key of EDITABLE) {
    if (body && Object.prototype.hasOwnProperty.call(body, key)) fields[key] = body[key];
  }
  let zoneIds: number[] | null | undefined;
  if (body && Object.prototype.hasOwnProperty.call(body, "zone_ids") && body.zone_ids != null) {
    zoneIds = intList(body.zone_ids);
    if (zoneIds == null) return NextResponse.json({ detail: "zone_ids must be a list of integers" }, { status: 400 });
  }
  try {
    let lifter = await updateLifter(id, fields);
    if (!lifter) return NextResponse.json({ detail: "Lifter not found" }, { status: 404 });
    if (zoneIds != null) {
      await setLifterZones(Number(id), zoneIds);
      lifter = (await getLifter(id)) || lifter;
    }
    return NextResponse.json(jsonSafe(await decorate(lifter)));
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
  const id = pathId((await ctx.params).lifter_id);
  if (id == null || !(await getLifter(id))) {
    return NextResponse.json({ detail: "Lifter not found" }, { status: 404 });
  }
  await deleteLifter(id);
  await deleteRosterPhoto(lifterPhotoDir(), Number(id));
  return NextResponse.json({ success: true });
}
