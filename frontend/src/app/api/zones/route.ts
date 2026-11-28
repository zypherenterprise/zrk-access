import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { jsonSafe, prisma } from "@/lib/prisma";

export const runtime = "nodejs";

function nowUtc(): string {
  return new Date().toISOString().slice(0, 19).replace("T", " ");
}

export async function GET(request: Request) {
  const gate = await guard("settings.view", request);
  if (!isSession(gate)) return gate;
  const zones = await prisma.zones.findMany({ orderBy: { name: "asc" } });
  return NextResponse.json(jsonSafe({ zones }));
}

export async function POST(request: Request) {
  const gate = await guard("settings.edit", request);
  if (!isSession(gate)) return gate;
  const body = (await request.json().catch(() => null)) as { name?: string; description?: string } | null;
  const name = (body?.name || "").trim();
  if (!name) return NextResponse.json({ detail: "Could not create zone: name is required" }, { status: 400 });
  try {
    const zone = await prisma.zones.create({
      data: { name, description: (body?.description || "").trim(), created_at: nowUtc() },
    });
    return NextResponse.json(jsonSafe(zone));
  } catch (err) {
    return NextResponse.json({ detail: `Could not create zone: ${err instanceof Error ? err.message : "error"}` }, { status: 400 });
  }
}
