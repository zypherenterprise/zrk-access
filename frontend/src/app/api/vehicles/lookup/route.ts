import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { plateFields, vehicleByPlate } from "@/lib/fleet-data";
import { jsonSafe } from "@/lib/prisma";
import { paramsOf, str } from "@/lib/route-query";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

export async function GET(request: Request) {
  const gate = await guard("fleet.view", request);
  if (!isSession(gate)) return gate;
  const plate = str(paramsOf(request), "plate").trim();
  if (!plate) return NextResponse.json({ detail: "plate is required" }, { status: 400 });
  const checked = plateFields(plate);
  const vehicle = checked.normalized ? await vehicleByPlate(plate) : null;
  return NextResponse.json(jsonSafe({
    found: vehicle != null,
    vehicle,
    normalized: checked.normalized,
    recognized_format: checked.recognized,
  }));
}
