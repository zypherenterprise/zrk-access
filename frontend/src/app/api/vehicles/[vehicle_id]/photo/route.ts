import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { getVehicle, setVehiclePhotoExt } from "@/lib/fleet-data";
import {
  deleteRosterPhoto,
  findPhoto,
  imageResponse,
  photoCache,
  photoMaxBytes,
  storeRosterPhoto,
  vehiclePhotoDir,
} from "@/lib/image-store";
import { intDefault, paramsOf, pathId } from "@/lib/route-query";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ vehicle_id: string }> };

export async function GET(request: Request, ctx: Ctx) {
  const gate = await guard("fleet.view", request);
  if (!isSession(gate)) return gate;
  const id = pathId((await ctx.params).vehicle_id);
  if (id == null) return NextResponse.json({ detail: "No photo for this vehicle." }, { status: 404 });
  const file = await findPhoto(vehiclePhotoDir(), Number(id));
  if (!file) return NextResponse.json({ detail: "No photo for this vehicle." }, { status: 404 });
  const width = intDefault(paramsOf(request).get("w"), 0);
  return imageResponse(file, width > 0 ? width : 0, photoCache());
}

export async function POST(request: Request, ctx: Ctx) {
  const gate = await guard("fleet.edit", request);
  if (!isSession(gate)) return gate;
  const id = pathId((await ctx.params).vehicle_id);
  if (id == null || !(await getVehicle(id))) {
    return NextResponse.json({ detail: "Vehicle not found" }, { status: 404 });
  }
  const form = await request.formData().catch(() => null);
  const file = form?.get("file");
  if (!(file instanceof File)) return NextResponse.json({ detail: "Empty file." }, { status: 400 });
  const raw = Buffer.from(await file.arrayBuffer());
  const saved = await storeRosterPhoto(vehiclePhotoDir(), Number(id), raw, photoMaxBytes("VISION_VEHICLE_PHOTO_MAX_BYTES"));
  if (!saved.ok) return NextResponse.json({ detail: saved.detail }, { status: saved.status });
  await setVehiclePhotoExt(id, saved.ext);
  return NextResponse.json({ success: true, photo_url: `/api/vehicles/${Number(id)}/photo` });
}

export async function DELETE(request: Request, ctx: Ctx) {
  const gate = await guard("fleet.edit", request);
  if (!isSession(gate)) return gate;
  const id = pathId((await ctx.params).vehicle_id);
  if (id == null || !(await getVehicle(id))) {
    return NextResponse.json({ detail: "Vehicle not found" }, { status: 404 });
  }
  await deleteRosterPhoto(vehiclePhotoDir(), Number(id));
  await setVehiclePhotoExt(id, "");
  return NextResponse.json({ success: true });
}
