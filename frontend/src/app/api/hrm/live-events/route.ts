import { NextResponse } from "next/server";
import { jsonSafe, prisma } from "@/lib/prisma";
import { hrmLiveGate, liveMethodLabel, titleName } from "@/lib/hrm-api";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type LiveRow = {
  id: bigint;
  employee_id: number | null;
  punched_at: string;
  created_at: string;
  raw_verify_mode: string | null;
  safe_name: string | null;
  employee_code: string | null;
  serial_number: string | null;
  zone_name: string | null;
};

function stampSeconds(createdAt: string): number {
  const s = createdAt.includes("T") ? createdAt : `${createdAt.replace(" ", "T")}Z`;
  const ms = Date.parse(s);
  return Number.isNaN(ms) ? 0 : ms / 1000;
}

export async function GET(request: Request) {
  const denied = await hrmLiveGate(request);
  if (denied) return denied;
  const url = new URL(request.url);
  const sinceRaw = url.searchParams.get("since");
  const sinceNum = sinceRaw == null || sinceRaw === "" ? null : Number(sinceRaw);
  const cutoff = sinceNum != null && Number.isFinite(sinceNum) ? sinceNum : Date.now() / 1000 - 30;
  const cutoffDate = new Date(Math.floor(cutoff) * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  const cutoffSql =
    `${cutoffDate.getUTCFullYear()}-${pad(cutoffDate.getUTCMonth() + 1)}-${pad(cutoffDate.getUTCDate())} ` +
    `${pad(cutoffDate.getUTCHours())}:${pad(cutoffDate.getUTCMinutes())}:${pad(cutoffDate.getUTCSeconds())}`;
  const rows = await prisma.$queryRaw<LiveRow[]>`
    SELECT p.id, p.employee_id, p.punched_at, p.created_at, p.raw_verify_mode,
      e.safe_name, e.employee_code, d.serial_number, z.name AS zone_name
    FROM hrm_attendance_punches p
    LEFT JOIN hrm_employees e ON e.id = p.employee_id
    JOIN hrm_devices d ON d.id = p.device_id
    LEFT JOIN zones z ON z.id = d.zone_id
    WHERE p.created_at >= ${cutoffSql}
    ORDER BY p.created_at DESC, p.id DESC
    LIMIT 40
  `;
  const events = rows
    .map((r) => {
      const base = stampSeconds(r.created_at);
      const ts = base + Number(r.id) / 1e9;
      const matched = r.employee_id != null && !!r.safe_name;
      const safe = r.safe_name || "";
      const gate = r.serial_number || "ZKTeco";
      return {
        id: String(r.id),
        ts,
        source: "zkteco",
        state: matched ? "authorized" : "missing",
        name: matched ? titleName(safe) : "Unknown",
        safe_name: matched ? safe : "",
        employee_code: matched ? (r.employee_code || "") : "",
        zone: r.zone_name || gate,
        method: liveMethodLabel(r.raw_verify_mode),
        punched_at: r.punched_at,
        photo_url: matched ? `/api/faces/${safe}/photo` : "",
      };
    })
    .filter((e) => e.ts > cutoff)
    .slice(0, 12);
  return NextResponse.json(jsonSafe({ events }));
}
