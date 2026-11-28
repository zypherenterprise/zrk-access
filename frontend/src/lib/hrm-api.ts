import { isIP } from "node:net";
import { NextResponse } from "next/server";
import { guard, guardAny, utcNow } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { prisma } from "@/lib/prisma";

/**
 * HRM route gates — match backend/permissions.py, not a single blanket.
 *
 *   hrm.manage     devices, shifts, access schedules, device actions (manager)
 *   employee.view  attendance sheet + punch log (operator)
 *   live           kiosk/monitor + people: dashboard.view OR employee.view
 */
export async function hrmGate(
  request: Request,
  permission: string = "hrm.manage",
): Promise<NextResponse | null> {
  const gate = await guard(permission, request);
  if (!isSession(gate)) return gate;
  return null;
}

/** Attendance + punch log — operators with People access, not only managers. */
export async function hrmPeopleGate(request: Request): Promise<NextResponse | null> {
  return hrmGate(request, "employee.view");
}

/** SpeedFace live strip on /monitor — PIN kiosk (dashboard.view) or operators. */
export async function hrmLiveGate(request: Request): Promise<NextResponse | null> {
  const gate = await guardAny(["dashboard.view", "employee.view"], request);
  if (!isSession(gate)) return gate;
  return null;
}

export function detail(message: string, status: number): NextResponse {
  return NextResponse.json({ detail: message }, { status });
}

const DAYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"] as const;
const DAY_LABEL: Record<(typeof DAYS)[number], string> = {
  sun: "Sun", mon: "Mon", tue: "Tue", wed: "Wed", thu: "Thu", fri: "Fri", sat: "Sat",
};
const HHMM = /^\d{2}:\d{2}$/;
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
const SERIAL_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{3,63}$/;
const DEFAULT_SHIFT = {
  name: "Day",
  in_window_start: "09:00",
  in_window_end: "14:00",
  out_window_start: "14:00",
};

type DayMap = Record<(typeof DAYS)[number], [string, string]>;

function siteTimeZone(): string {
  const name = (process.env.VISION_HRM_TZ || "").trim();
  if (!name || /^(utc|etc\/utc|gmt|etc\/gmt)$/i.test(name)) return "Asia/Karachi";
  return name;
}

function timeZoneOffsetMs(date: Date, timeZone: string): number {
  const fmt = new Intl.DateTimeFormat("en-US", {
    timeZone,
    hour12: false,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
  const parts = Object.fromEntries(fmt.formatToParts(date).map((p) => [p.type, p.value]));
  const hour = Number(parts.hour) % 24;
  const asUtc = Date.UTC(
    Number(parts.year),
    Number(parts.month) - 1,
    Number(parts.day),
    hour,
    Number(parts.minute),
    Number(parts.second),
  );
  return asUtc - date.getTime();
}

function localParts(dt: Date): { y: number; m: number; d: number; hh: number; mm: number; ss: number } {
  const timeZone = siteTimeZone();
  try {
    const off = timeZoneOffsetMs(dt, timeZone);
    const local = new Date(dt.getTime() + off);
    return {
      y: local.getUTCFullYear(),
      m: local.getUTCMonth() + 1,
      d: local.getUTCDate(),
      hh: local.getUTCHours(),
      mm: local.getUTCMinutes(),
      ss: local.getUTCSeconds(),
    };
  } catch {
    const local = new Date(dt.getTime() + 5 * 3600 * 1000);
    return {
      y: local.getUTCFullYear(),
      m: local.getUTCMonth() + 1,
      d: local.getUTCDate(),
      hh: local.getUTCHours(),
      mm: local.getUTCMinutes(),
      ss: local.getUTCSeconds(),
    };
  }
}

export function localDateString(dt = new Date()): string {
  const p = localParts(dt);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${p.y}-${pad(p.m)}-${pad(p.d)}`;
}

function localTimeString(dt: Date): string {
  const p = localParts(dt);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(p.hh)}:${pad(p.mm)}`;
}

export function pktWall(iso: string | null | undefined): string {
  const dt = parseIso(iso);
  if (!dt) return "";
  const p = localParts(dt);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${p.y}-${pad(p.m)}-${pad(p.d)} ${pad(p.hh)}:${pad(p.mm)}:${pad(p.ss)}`;
}

export function isoUtc(dt: Date): string {
  const pad = (n: number, w = 2) => String(n).padStart(w, "0");
  return (
    `${dt.getUTCFullYear()}-${pad(dt.getUTCMonth() + 1)}-${pad(dt.getUTCDate())}` +
    `T${pad(dt.getUTCHours())}:${pad(dt.getUTCMinutes())}:${pad(dt.getUTCSeconds())}.` +
    `${pad(dt.getUTCMilliseconds(), 3)}Z`
  );
}

export function localDayBounds(dateStr: string): { startIso: string; endIso: string } {
  const [y, m, d] = dateStr.split("-").map(Number);
  const timeZone = siteTimeZone();
  const startGuess = new Date(Date.UTC(y, m - 1, d, 0, 0, 0));
  const endGuess = new Date(Date.UTC(y, m - 1, d, 23, 59, 59, 999));
  let startOff = 5 * 3600 * 1000;
  let endOff = startOff;
  try {
    startOff = timeZoneOffsetMs(startGuess, timeZone);
    endOff = timeZoneOffsetMs(endGuess, timeZone);
  } catch {
    /* PKT */
  }
  return {
    startIso: isoUtc(new Date(Date.UTC(y, m - 1, d, 0, 0, 0) - startOff)),
    endIso: isoUtc(new Date(Date.UTC(y, m - 1, d, 23, 59, 59, 999) - endOff)),
  };
}

export function parseIso(raw: string | null | undefined): Date | null {
  if (raw == null) return null;
  let s = String(raw).trim();
  if (!s) return null;
  if (!s.includes("T") && /^\d{4}-\d{2}-\d{2} /.test(s)) s = `${s.replace(" ", "T")}Z`;
  else if (!s.endsWith("Z") && !/[+-]\d{2}:\d{2}$/.test(s)) s = `${s}Z`;
  const dt = new Date(s);
  return Number.isNaN(dt.getTime()) ? null : dt;
}

export function isDeviceOnline(lastSeen: string | null | undefined): boolean {
  const dt = parseIso(lastSeen);
  if (!dt) return false;
  return Date.now() - dt.getTime() < 300_000;
}

export function parseIpv4(host: string): string {
  let s = (host || "").trim();
  s = s.replace("rtsp://", "").replace("http://", "").replace("https://", "");
  if (s.includes("@")) s = s.slice(s.lastIndexOf("@") + 1);
  s = s.split("/")[0].split("?")[0];
  if (s.includes(":")) s = s.slice(0, s.lastIndexOf(":"));
  if (isIP(s) !== 4) throw new Error("bad ip");
  return s;
}

function countFromSizes(sizes: Record<string, unknown>, key: string): number | null {
  const v = sizes[key];
  if (typeof v === "boolean") return null;
  if (typeof v === "number" && Number.isInteger(v)) return v;
  if (v && typeof v === "object") {
    const obj = v as Record<string, unknown>;
    for (const nested of ["used", "count", "value"]) {
      const n = obj[nested];
      if (typeof n === "number" && Number.isInteger(n)) return n;
    }
  }
  return null;
}

function healthSummary(sizes: Record<string, unknown> | null): Record<string, number | null> | null {
  if (!sizes) return null;
  const out = {
    users: countFromSizes(sizes, "users"),
    faces: countFromSizes(sizes, "faces"),
    fingers: countFromSizes(sizes, "fingers"),
    records: countFromSizes(sizes, "records"),
  };
  if (Object.values(out).every((v) => v == null)) return null;
  return out;
}

function parseHealth(raw: string | null | undefined): Record<string, unknown> | null {
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as unknown;
    return parsed && typeof parsed === "object" && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : null;
  } catch {
    return null;
  }
}

type DeviceRow = {
  id: bigint;
  serial_number: string;
  zone_id: number | null;
  lan_ip: string | null;
  zk_port: number;
  zk_comm_key: number;
  last_seen_at: string | null;
  status: string;
  firmware: string | null;
  platform: string | null;
  fp_version: string | null;
  device_time_at: string | null;
  health_json: string | null;
  last_health_at: string | null;
  last_punch_at: string | null;
  model: string;
  created_at: string;
};

/** Public device shape from store._device_public. zk_comm_key is never copied out. */
export function devicePublic(
  row: DeviceRow,
  zoneName: string | null,
): Record<string, unknown> {
  const sizes = parseHealth(row.health_json);
  const summary = healthSummary(sizes);
  const zone = row.zone_id != null ? { id: row.zone_id, name: zoneName } : null;
  const online = isDeviceOnline(row.last_seen_at);
  return {
    id: Number(row.id),
    serial_number: row.serial_number,
    serialNumber: row.serial_number,
    model: row.model || "SpeedFace-V5L",
    zone_id: row.zone_id,
    locationId: row.zone_id,
    lan_ip: row.lan_ip,
    lanIp: row.lan_ip,
    zk_port: row.zk_port || 4370,
    zkPort: row.zk_port || 4370,
    has_comm_key: true,
    last_seen_at: row.last_seen_at,
    lastSeenAt: row.last_seen_at,
    status: row.status || "OFFLINE",
    firmware: row.firmware,
    platform: row.platform,
    fp_version: row.fp_version,
    fpVersion: row.fp_version,
    device_time_at: row.device_time_at,
    deviceTimeAt: row.device_time_at,
    health_json: row.health_json,
    healthSizes: sizes,
    health_sizes: sizes,
    healthSummary: summary,
    last_health_at: row.last_health_at,
    lastHealthAt: row.last_health_at,
    last_punch_at: row.last_punch_at,
    lastPunchAt: row.last_punch_at,
    created_at: row.created_at,
    location: zone,
    online,
  };
}

export async function loadDevices(): Promise<Record<string, unknown>[]> {
  const [rows, zones] = await Promise.all([
    prisma.hrm_devices.findMany({ orderBy: { serial_number: "asc" } }),
    prisma.zones.findMany({ select: { id: true, name: true } }),
  ]);
  const names = new Map(zones.map((z) => [Number(z.id), z.name]));
  return rows.map((row) => devicePublic(row, row.zone_id == null ? null : names.get(row.zone_id) ?? null));
}

export function titleName(safe: string): string {
  return safe
    .replace(/_/g, " ")
    .replace(/\S+/g, (w) => w.charAt(0).toUpperCase() + w.slice(1).toLowerCase());
}

export function verifyModeLabel(verifyMode: string | null | undefined): string {
  const raw = String(verifyMode || "").trim();
  if (raw === "1" || raw === "fp") return "Fingerprint";
  if (raw === "15" || raw === "face" || raw === "3") return "Face";
  if (raw === "0" || raw === "password" || raw === "2") return "Password / PIN";
  if (raw) return `Verify ${raw}`;
  return "Reader";
}

export function liveMethodLabel(verifyMode: string | null | undefined): string {
  const raw = String(verifyMode || "").trim().toLowerCase();
  if (raw === "1" || raw === "23" || raw === "fp" || raw === "fingerprint") return "ZK fingerprint";
  if (raw === "3" || raw === "15" || raw === "face") return "ZK face";
  if (raw) return `ZK verify ${raw}`;
  return "ZKTeco";
}

export function intParam(raw: string | null): number | null {
  if (raw == null || raw === "") return null;
  if (!/^-?\d+$/.test(raw)) return null;
  return Number(raw);
}

export function validDate(raw: string | null | undefined): raw is string {
  return !!raw && DATE_RE.test(raw);
}

function mins(hhmm: string): number {
  const [h, m] = hhmm.split(":").map(Number);
  return h * 60 + m;
}

function inSpan(t: number, start: number, end: number): boolean {
  if (start === end) return false;
  if (start < end) return start <= t && t < end;
  return t >= start || t < end;
}

function classifyPunch(timeHhmm: string, shift: { in_window_start: string; in_window_end: string; out_window_start: string }): string {
  const t = mins(timeHhmm);
  const inS = mins(shift.in_window_start);
  const inE = mins(shift.in_window_end);
  const outS = mins(shift.out_window_start);
  if (inSpan(t, inS, inE)) return "in";
  if (outS !== inS && inSpan(t, outS, inS)) return "out";
  return "outside";
}

function pickShift(punchTimes: string[], shifts: { in_window_start: string; in_window_end: string; out_window_start: string; name?: string }[]) {
  if (!shifts.length) return DEFAULT_SHIFT;
  if (!punchTimes.length) return shifts[0];
  let best = shifts[0];
  let bestScore = -1;
  for (const s of shifts) {
    let score = 0;
    for (const h of punchTimes) {
      const kind = classifyPunch(h, s);
      if (kind === "in") score += 3;
      else if (kind === "out") score += 1;
    }
    if (score > bestScore) {
      best = s;
      bestScore = score;
    }
  }
  return best;
}

async function shiftsForZone(zoneId: number | null) {
  let rows = zoneId != null
    ? await prisma.hrm_shift_windows.findMany({
        where: { zone_id: zoneId },
        orderBy: [{ in_window_start: "asc" }, { id: "asc" }],
      })
    : [];
  if (!rows.length) {
    rows = await prisma.hrm_shift_windows.findMany({
      where: { zone_id: null },
      orderBy: [{ in_window_start: "asc" }, { id: "asc" }],
    });
  }
  if (!rows.length) return [DEFAULT_SHIFT];
  return rows;
}

async function recomputeAttendance(employeeId: number, dateStr: string): Promise<void> {
  const emp = await prisma.hrm_employees.findUnique({ where: { id: BigInt(employeeId) } });
  if (!emp || emp.deleted_at) return;
  const zoneRows = await prisma.employee_zones.findMany({
    where: { employee_name: emp.safe_name },
    select: { zone_id: true },
    orderBy: { zone_id: "asc" },
  });
  const shifts = await shiftsForZone(zoneRows[0]?.zone_id ?? null);
  const { startIso, endIso } = localDayBounds(dateStr);
  const punches = await prisma.hrm_attendance_punches.findMany({
    where: { employee_id: employeeId, punched_at: { gte: startIso, lte: endIso } },
    orderBy: { punched_at: "asc" },
    select: { punched_at: true },
  });
  const punchTimes: { dt: Date; hhmm: string }[] = [];
  for (const p of punches) {
    const dt = parseIso(p.punched_at);
    if (!dt) continue;
    punchTimes.push({ dt, hhmm: localTimeString(dt) });
  }
  const shift = pickShift(punchTimes.map((p) => p.hhmm), shifts);
  const ins: Date[] = [];
  const outs: Date[] = [];
  for (const p of punchTimes) {
    const kind = classifyPunch(p.hhmm, shift);
    if (kind === "in") ins.push(p.dt);
    else if (kind === "out") outs.push(p.dt);
  }
  ins.sort((a, b) => a.getTime() - b.getTime());
  outs.sort((a, b) => a.getTime() - b.getTime());
  const checkInDt = ins[0] ?? null;
  const checkOutDt = outs.length ? outs[outs.length - 1] : null;
  const checkIn = checkInDt ? isoUtc(checkInDt) : null;
  const checkOut = checkOutDt ? isoUtc(checkOutDt) : null;
  let status: string;
  if (!checkIn && !checkOut) status = "ABSENT";
  else if (checkOut && !checkIn) status = "INCOMPLETE";
  else {
    const inTime = localTimeString(checkInDt as Date);
    status = mins(inTime) <= mins(shift.in_window_start) ? "PRESENT" : "LATE";
  }
  const now = utcNow();
  const existing = await prisma.hrm_attendance_records.findUnique({
    where: { employee_id_date: { employee_id: employeeId, date: dateStr } },
  });
  if (existing) {
    await prisma.hrm_attendance_records.update({
      where: { id: existing.id },
      data: { check_in_at: checkIn, check_out_at: checkOut, status, updated_at: now },
    });
  } else {
    await prisma.hrm_attendance_records.create({
      data: {
        employee_id: employeeId,
        date: dateStr,
        check_in_at: checkIn,
        check_out_at: checkOut,
        status,
        created_at: now,
        updated_at: now,
      },
    });
  }
}

type AttendanceEmp = { id: bigint; safe_name: string; employee_code: string };

async function attendanceEmployees(zoneId: number, dateStr: string): Promise<AttendanceEmp[]> {
  const { startIso, endIso } = localDayBounds(dateStr);
  return prisma.$queryRaw<AttendanceEmp[]>`
    SELECT e.id, e.safe_name, e.employee_code
    FROM hrm_employees e
    WHERE e.deleted_at IS NULL AND e.status = 'ACTIVE' AND (
      EXISTS (
        SELECT 1 FROM employee_zones ez
        WHERE ez.employee_name = e.safe_name AND ez.zone_id = ${zoneId}
      )
      OR EXISTS (
        SELECT 1 FROM hrm_attendance_punches p
        JOIN hrm_devices d ON d.id = p.device_id
        WHERE p.employee_id = e.id
          AND p.punched_at >= ${startIso} AND p.punched_at <= ${endIso}
          AND (d.zone_id = ${zoneId} OR d.zone_id IS NULL)
      )
    )
    ORDER BY e.safe_name
  `;
}

async function ensureAbsent(zoneId: number, dateStr: string): Promise<void> {
  const shifts = await shiftsForZone(zoneId);
  const now = new Date();
  const today = localDateString(now);
  const nowHhmm = localTimeString(now);
  const t = mins(nowHhmm);
  const sameDay = shifts.filter((s) => mins(s.in_window_start) <= mins(s.in_window_end));
  const overnight = shifts.filter((s) => mins(s.in_window_start) > mins(s.in_window_end));
  let pastSame = true;
  if (sameDay.length) pastSame = t >= Math.max(...sameDay.map((s) => mins(s.in_window_end)));
  const overnightOpen = overnight.some((s) => inSpan(t, mins(s.in_window_start), mins(s.in_window_end)));
  const isPast = dateStr < today;
  const isTodayClosed = dateStr === today && pastSame && !overnightOpen;
  if (!isPast && !isTodayClosed) return;
  const emps = await attendanceEmployees(zoneId, dateStr);
  const recs = await prisma.hrm_attendance_records.findMany({ where: { date: dateStr } });
  const byEmp = new Map(recs.map((r) => [r.employee_id, r]));
  const stamp = utcNow();
  for (const emp of emps) {
    const rec = byEmp.get(Number(emp.id));
    const status = rec?.status ?? "ABSENT";
    if (status === "ABSENT" && !rec?.check_in_at) {
      if (rec) {
        await prisma.hrm_attendance_records.update({
          where: { id: rec.id },
          data: { check_in_at: null, check_out_at: null, status: "ABSENT", updated_at: stamp },
        });
      } else {
        await prisma.hrm_attendance_records.create({
          data: {
            employee_id: Number(emp.id),
            date: dateStr,
            check_in_at: null,
            check_out_at: null,
            status: "ABSENT",
            created_at: stamp,
            updated_at: stamp,
          },
        });
      }
    }
  }
}

export async function attendancePayload(zoneId: number, dateStr: string) {
  await ensureAbsent(zoneId, dateStr);
  const emps = await attendanceEmployees(zoneId, dateStr);
  for (const emp of emps) await recomputeAttendance(Number(emp.id), dateStr);
  const recs = await prisma.hrm_attendance_records.findMany({ where: { date: dateStr } });
  const byEmp = new Map(recs.map((r) => [r.employee_id, r]));
  const rows = emps.map((emp) => {
    const rec = byEmp.get(Number(emp.id));
    return {
      employee_id: Number(emp.id),
      safe_name: emp.safe_name,
      employee_code: emp.employee_code,
      status: rec?.status ?? "ABSENT",
      check_in_at: rec?.check_in_at ?? null,
      check_out_at: rec?.check_out_at ?? null,
    };
  });
  const counts = { PRESENT: 0, LATE: 0, ABSENT: 0, INCOMPLETE: 0 } as Record<string, number>;
  for (const r of rows) counts[r.status] = (counts[r.status] ?? 0) + 1;
  return { date: dateStr, zone_id: zoneId, rows, counts };
}

export async function listShifts() {
  const [rows, zones] = await Promise.all([
    prisma.hrm_shift_windows.findMany(),
    prisma.zones.findMany({ select: { id: true, name: true } }),
  ]);
  const names = new Map(zones.map((z) => [Number(z.id), z.name]));
  const out = rows.map((r) => {
    const zoneName = r.zone_id == null ? null : names.get(r.zone_id) ?? null;
    return {
      id: Number(r.id),
      zone_id: r.zone_id,
      name: r.name,
      in_window_start: r.in_window_start,
      in_window_end: r.in_window_end,
      out_window_start: r.out_window_start,
      created_at: r.created_at,
      updated_at: r.updated_at,
      zone_name: zoneName,
      location: r.zone_id == null ? null : { id: r.zone_id, name: zoneName },
    };
  });
  out.sort((a, b) => {
    const an = a.zone_id == null ? 0 : 1;
    const bn = b.zone_id == null ? 0 : 1;
    if (an !== bn) return an - bn;
    const zn = (a.zone_name || "").localeCompare(b.zone_name || "");
    if (zn) return zn;
    const wn = a.in_window_start.localeCompare(b.in_window_start);
    if (wn) return wn;
    return a.id - b.id;
  });
  return out;
}

export function validHhmm(value: string): boolean {
  return HHMM.test(value);
}

export function alwaysOpenDays(): DayMap {
  const out = {} as DayMap;
  for (const d of DAYS) out[d] = ["00:00", "23:59"];
  return out;
}

export function validateDays(days: unknown, alwaysOpen: boolean): DayMap {
  if (alwaysOpen) return alwaysOpenDays();
  if (!days || typeof days !== "object" || Array.isArray(days)) {
    throw new Error("days must be an object with sun..sat windows");
  }
  const src = days as Record<string, unknown>;
  const out = {} as DayMap;
  for (const key of DAYS) {
    const raw = src[key];
    if (raw == null || raw === "" || raw === false) {
      out[key] = ["01:00", "00:00"];
      continue;
    }
    let start: unknown;
    let end: unknown;
    if (Array.isArray(raw) && raw.length >= 2) {
      start = raw[0];
      end = raw[1];
    } else if (raw && typeof raw === "object") {
      start = (raw as { start?: unknown }).start;
      end = (raw as { end?: unknown }).end;
    } else {
      throw new Error(`Invalid window for ${key}`);
    }
    const a = String(start ?? "").trim();
    const b = String(end ?? "").trim();
    if (!HHMM.test(a) || !HHMM.test(b)) throw new Error(`${key} times must be HH:mm`);
    out[key] = [a, b];
  }
  return out;
}

export function explainDays(days: DayMap, alwaysOpen: boolean): string {
  if (alwaysOpen) return "Door unlock allowed every day, all day (00:00–23:59).";
  const bits: string[] = [];
  for (const key of DAYS) {
    const [start, end] = days[key];
    if (start > end) continue;
    bits.push(`${DAY_LABEL[key]} ${start}–${end}`);
  }
  if (!bits.length) return "No open days configured (door stays locked).";
  return `Door unlock: ${bits.join(", ")}.`;
}

export function accessPublic(row: {
  id: bigint;
  zone_id: number | null;
  name: string;
  always_open: number;
  days_json: string;
  zk_tz_id: number;
  created_at: string;
  updated_at: string;
}, zoneName: string | null) {
  const always = Boolean(row.always_open);
  let rawDays: unknown = {};
  try {
    rawDays = JSON.parse(row.days_json || "{}");
  } catch {
    rawDays = {};
  }
  let days: DayMap;
  try {
    days = validateDays(rawDays, always);
  } catch {
    days = always ? alwaysOpenDays() : (rawDays as DayMap);
  }
  return {
    id: Number(row.id),
    zone_id: row.zone_id,
    name: row.name,
    always_open: always,
    days_json: row.days_json,
    zk_tz_id: row.zk_tz_id,
    created_at: row.created_at,
    updated_at: row.updated_at,
    zone_name: zoneName,
    days,
    summary: explainDays(days, always),
    location: row.zone_id == null ? null : { id: row.zone_id, name: zoneName },
  };
}

export async function listAccessSchedules() {
  const [rows, zones] = await Promise.all([
    prisma.hrm_access_schedules.findMany(),
    prisma.zones.findMany({ select: { id: true, name: true } }),
  ]);
  const names = new Map(zones.map((z) => [Number(z.id), z.name]));
  const out = rows.map((r) => accessPublic(r, r.zone_id == null ? null : names.get(r.zone_id) ?? null));
  out.sort((a, b) => {
    const an = a.zone_id == null ? 0 : 1;
    const bn = b.zone_id == null ? 0 : 1;
    if (an !== bn) return an - bn;
    return (a.zone_name || "").localeCompare(b.zone_name || "");
  });
  return out;
}

export function serialOk(sn: string): boolean {
  return SERIAL_RE.test(sn);
}

/** Forward method, query, body, and cookie to the Python backend on the same path. */
export async function proxyPython(request: Request): Promise<NextResponse> {
  const denied = await hrmGate(request);
  if (denied) return denied;
  const url = new URL(request.url);
  const base = (process.env.BACKEND_URL || "http://127.0.0.1:8000").replace(/\/$/, "");
  const headers = new Headers();
  const cookie = request.headers.get("cookie");
  if (cookie) headers.set("cookie", cookie);
  const csrf = request.headers.get("x-csrf-token");
  if (csrf) headers.set("x-csrf-token", csrf);
  const contentType = request.headers.get("content-type");
  if (contentType) headers.set("content-type", contentType);
  const method = request.method.toUpperCase();
  const init: RequestInit = { method, headers, cache: "no-store" };
  if (method !== "GET" && method !== "HEAD") {
    const buf = Buffer.from(await request.arrayBuffer());
    if (buf.length) init.body = buf;
  }
  let upstream: Response;
  try {
    upstream = await fetch(`${base}${url.pathname}${url.search}`, init);
  } catch {
    return detail("SpeedFace service did not answer.", 502);
  }
  const body = await upstream.arrayBuffer();
  const out = new Headers();
  const ct = upstream.headers.get("content-type");
  if (ct) out.set("content-type", ct);
  return new NextResponse(body, { status: upstream.status, headers: out });
}

export { utcNow };
