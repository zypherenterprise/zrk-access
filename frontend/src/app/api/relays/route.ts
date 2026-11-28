import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { createRelay, errorJson, listRelays } from "@/lib/vision-records";

export const runtime = "nodejs";

export async function GET(request: Request) {
  const gate = await guard("hardware.view", request);
  if (!isSession(gate)) return gate;
  return NextResponse.json(await listRelays());
}

export async function POST(request: Request) {
  const gate = await guard("hardware.control", request);
  if (!isSession(gate)) return gate;
  const body = (await request.json().catch(() => ({}))) as Record<string, unknown>;
  try {
    return NextResponse.json(await createRelay(body));
  } catch (err) {
    const { body: detail, status } = errorJson(err);
    return NextResponse.json(detail, { status });
  }
}
