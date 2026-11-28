import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { vehicleTypes } from "@/lib/fleet-data";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

export async function GET(request: Request) {
  const gate = await guard("fleet.view", request);
  if (!isSession(gate)) return gate;
  return NextResponse.json({ types: await vehicleTypes() });
}
