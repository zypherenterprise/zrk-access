import { NextResponse } from "next/server";
import { Prisma } from "@prisma/client";
import { jsonSafe, prisma } from "@/lib/prisma";
import {
  detail,
  hrmPeopleGate,
  intParam,
  loadDevices,
  localDayBounds,
  pktWall,
  titleName,
  validDate,
  verifyModeLabel,
} from "@/lib/hrm-api";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type PunchSql = {
  id: bigint;
  employee_id: number | null;
  device_id: number;
  punched_at: string;
  raw_verify_mode: string | null;
  safe_name: string | null;
  employee_code: string | null;
  serial_number: string | null;
  lan_ip: string | null;
  zone_id: number | null;
  zone_name: string | null;
};

export async function GET(request: Request) {
  const denied = await hrmPeopleGate(request);
  if (denied) return denied;
  const url = new URL(request.url);
  const dateFrom = url.searchParams.get("date_from");
  const dateTo = url.searchParams.get("date_to");
  for (const raw of [dateFrom, dateTo]) {
    if (raw && !validDate(raw)) return detail("date_from / date_to must be YYYY-MM-DD", 400);
  }
  const q = (url.searchParams.get("q") || "").trim();
  const decision = (url.searchParams.get("decision") || "").trim().toLowerCase();
  const zoneId = intParam(url.searchParams.get("zone_id"));
  const deviceId = intParam(url.searchParams.get("device_id"));
  const page = Math.max(0, intParam(url.searchParams.get("page")) ?? 0);
  const pageSize = Math.max(1, Math.min(intParam(url.searchParams.get("page_size")) ?? 25, 200));

  const where: Prisma.Sql[] = [Prisma.sql`TRUE`];
  if (dateFrom && validDate(dateFrom)) {
    const { startIso } = localDayBounds(dateFrom);
    where.push(Prisma.sql`p.punched_at >= ${startIso}`);
  }
  if (dateTo && validDate(dateTo)) {
    const { endIso } = localDayBounds(dateTo);
    where.push(Prisma.sql`p.punched_at <= ${endIso}`);
  }
  if (deviceId) where.push(Prisma.sql`p.device_id = ${deviceId}`);
  if (zoneId) where.push(Prisma.sql`d.zone_id = ${zoneId}`);
  if (q) {
    const like = `%${q}%`;
    where.push(Prisma.sql`(
      p.raw_pin ILIKE ${like}
      OR COALESCE(e.safe_name, '') ILIKE ${like}
      OR COALESCE(e.employee_code, '') ILIKE ${like}
      OR COALESCE(d.serial_number, '') ILIKE ${like}
      OR COALESCE(z.name, '') ILIKE ${like}
    )`);
  }
  const whereSql = Prisma.join(where, " AND ");
  let decSql = Prisma.sql``;
  if (decision === "entered") decSql = Prisma.sql` AND p.employee_id IS NOT NULL`;
  else if (decision === "unknown" || decision === "tried") decSql = Prisma.sql` AND p.employee_id IS NULL`;

  const counts = await prisma.$queryRaw<Array<{ n: bigint; entered: bigint; unknown: bigint }>>`
    SELECT COUNT(*) AS n,
      COALESCE(SUM(CASE WHEN p.employee_id IS NOT NULL THEN 1 ELSE 0 END), 0) AS entered,
      COALESCE(SUM(CASE WHEN p.employee_id IS NULL THEN 1 ELSE 0 END), 0) AS unknown
    FROM hrm_attendance_punches p
    LEFT JOIN hrm_employees e ON e.id = p.employee_id
    JOIN hrm_devices d ON d.id = p.device_id
    LEFT JOIN zones z ON z.id = d.zone_id
    WHERE ${whereSql}
  `;
  const entered = Number(counts[0]?.entered ?? 0);
  const unknown = Number(counts[0]?.unknown ?? 0);
  const totalAll = Number(counts[0]?.n ?? 0);
  const total = decision === "entered" ? entered : (decision === "unknown" || decision === "tried" ? unknown : totalAll);
  const offset = page * pageSize;
  const rows = await prisma.$queryRaw<PunchSql[]>`
    SELECT p.id, p.employee_id, p.device_id, p.punched_at, p.raw_verify_mode,
      e.safe_name, e.employee_code, d.serial_number, d.lan_ip, d.zone_id, z.name AS zone_name
    FROM hrm_attendance_punches p
    LEFT JOIN hrm_employees e ON e.id = p.employee_id
    JOIN hrm_devices d ON d.id = p.device_id
    LEFT JOIN zones z ON z.id = d.zone_id
    WHERE ${whereSql}${decSql}
    ORDER BY p.punched_at DESC, p.id DESC
    LIMIT ${pageSize} OFFSET ${offset}
  `;
  const devices = await loadDevices();
  return NextResponse.json(jsonSafe({
    rows: rows.map((r) => {
      const matched = r.employee_id != null;
      const name = r.safe_name || "";
      return {
        id: Number(r.id),
        decision: matched ? "entered" : "unknown",
        name: name ? titleName(name) : "Unknown",
        safe_name: name,
        employee_code: r.employee_code || "",
        method: verifyModeLabel(r.raw_verify_mode),
        punched_at: r.punched_at,
        punched_at_local: pktWall(r.punched_at),
        device_id: r.device_id,
        device_serial: r.serial_number,
        lan_ip: r.lan_ip,
        zone_id: r.zone_id,
        zone: r.zone_name || "",
        photo_url: name ? `/api/faces/${name}/photo` : "",
      };
    }),
    total,
    page,
    page_size: pageSize,
    counts: { all: totalAll, entered, unknown },
    siteClock: "PKT+05",
    devices: devices.map((d) => ({
      id: d.id,
      serial: d.serial_number,
      zone: d.location && typeof d.location === "object" ? (d.location as { name?: string | null }).name ?? null : null,
    })),
  }));
}
