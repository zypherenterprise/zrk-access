import { NextResponse } from "next/server";
import { jsonSafe, prisma } from "@/lib/prisma";
import { detail, hrmGate, listShifts, utcNow, validHhmm } from "@/lib/hrm-api";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(request: Request) {
  const denied = await hrmGate(request);
  if (denied) return denied;
  return NextResponse.json(jsonSafe(await listShifts()));
}

export async function POST(request: Request) {
  const denied = await hrmGate(request);
  if (denied) return denied;
  const body = (await request.json().catch(() => null)) as {
    zone_id?: number | null;
    name?: string;
    in_window_start?: string;
    in_window_end?: string;
    out_window_start?: string;
  } | null;
  const start = body?.in_window_start || "";
  const end = body?.in_window_end || "";
  const out = body?.out_window_start || "";
  if (!validHhmm(start) || !validHhmm(end) || !validHhmm(out)) {
    return detail("Use HH:mm format", 400);
  }
  const name = (body?.name || "").trim() || "Shift";
  const now = utcNow();
  const row = await prisma.hrm_shift_windows.create({
    data: {
      zone_id: body?.zone_id ? Number(body.zone_id) : null,
      name,
      in_window_start: start,
      in_window_end: end,
      out_window_start: out,
      created_at: now,
      updated_at: now,
    },
  });
  return NextResponse.json(jsonSafe({
    id: Number(row.id),
    zone_id: row.zone_id,
    name: row.name,
    in_window_start: row.in_window_start,
    in_window_end: row.in_window_end,
    out_window_start: row.out_window_start,
    created_at: row.created_at,
    updated_at: row.updated_at,
  }));
}
