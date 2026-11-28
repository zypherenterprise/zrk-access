import { Prisma } from "@prisma/client";
import { describeClip } from "@/lib/describe-clip";
import { currentMatcher, type HazardMatcher } from "@/lib/hazard-match";
import { prisma } from "@/lib/prisma";
import { listEnrolledNames } from "@/lib/repo-paths";
import { visionFetch } from "@/lib/vision-proxy";

const ACCESS_ONLY = Prisma.sql`access_status IN ('authorized', 'unauthorized', 'missing')`;
const SHUTTER_ONLY = Prisma.sql`access_status IN ('shutter_open', 'shutter_closed')`;

type Row = Record<string, unknown>;

function asRows(value: unknown): Row[] {
  return value as Row[];
}

function useResolvedZone(row: Row): void {
  const resolved = row.zone_name_resolved;
  delete row.zone_name_resolved;
  if (resolved) row.zone_name = resolved;
  else if (!row.zone_name) row.zone_name = row.gate || "";
}

function readyClip(row: Row): void {
  if (row.clip_status !== "ready") {
    row.clip_path = "";
    row.clip_poster = "";
  }
}

const LOG_JOINS = Prisma.sql`
  FROM access_logs l
  LEFT JOIN cameras c ON l.camera_id = c.id
  LEFT JOIN zones zn ON zn.id = l.zone_id
  LEFT JOIN zones czn ON czn.id = c.zone_id
  LEFT JOIN clips clp ON l.clip_id = clp.id
`;

const LOG_SELECT = Prisma.sql`
  SELECT l.*,
    COALESCE(zn.name, NULLIF(l.zone_name, ''), czn.name, NULLIF(c.zone_name, ''), '') AS zone_name_resolved,
    c.name AS camera_name,
    c.gate_label AS camera_gate_label,
    clp.path AS clip_path,
    clp.poster AS clip_poster,
    clp.duration_ms AS clip_duration_ms,
    clp.status AS clip_status,
    clp.caption AS clip_caption
`;

function logFilters(input: {
  status: string;
  search: string;
  cameraId: number | null;
  start: string;
  end: string;
  person: string;
  designation: string;
  source: string;
}): Prisma.Sql {
  const parts: Prisma.Sql[] = [];
  if (input.status === "granted") parts.push(Prisma.sql`l.access_status = 'authorized'`);
  else if (input.status === "denied") parts.push(Prisma.sql`l.access_status = 'missing'`);
  else if (input.status === "zone_violation") parts.push(Prisma.sql`l.access_status = 'unauthorized'`);
  else if (input.status === "fire") parts.push(Prisma.sql`l.access_status = 'fire'`);
  else if (input.status === "smoke") parts.push(Prisma.sql`l.access_status = 'smoke'`);
  else if (input.status === "shutter") parts.push(Prisma.sql`l.${SHUTTER_ONLY}`);
  else if (input.status === "access") parts.push(Prisma.sql`l.${ACCESS_ONLY}`);

  const q = input.search.trim();
  if (q) {
    const like = `%${q}%`;
    parts.push(Prisma.sql`(l.name LIKE ${like} OR l.gate LIKE ${like} OR l.zone_name LIKE ${like})`);
  }
  const person = input.person.trim();
  if (person) {
    const key = person.toLowerCase();
    parts.push(Prisma.sql`(LOWER(l.employee_key) = ${key} OR LOWER(REPLACE(l.name, ' ', '_')) = ${key} OR l.name LIKE ${"%" + person + "%"})`);
  }
  if (input.cameraId != null) parts.push(Prisma.sql`l.camera_id = ${input.cameraId}`);
  const source = input.source.trim().toLowerCase();
  if (source === "camera" || source === "zkteco") parts.push(Prisma.sql`l.source = ${source}`);
  const designation = input.designation.trim();
  if (designation) {
    parts.push(Prisma.sql`l.employee_key IN (SELECT employee_name FROM employee_designations WHERE designation = ${designation})`);
  }
  if (input.start) parts.push(Prisma.sql`l.timestamp >= ${input.start}`);
  if (input.end) parts.push(Prisma.sql`l.timestamp <= ${input.end}`);
  return parts.length ? Prisma.sql`WHERE ${Prisma.join(parts, " AND ")}` : Prisma.empty;
}

function shapeLog(row: Row, matcher: HazardMatcher): Row {
  useResolvedZone(row);
  readyClip(row);
  let caption = String(row.clip_caption || "");
  delete row.clip_caption;
  if (row.clip_status !== "ready") caption = "";
  row.flags = matcher.flagsFor({ caption, accessStatus: String(row.access_status || "") });
  return row;
}

export async function accessLogs(input: {
  limit: number;
  offset: number;
  status: string;
  search: string;
  cameraId: number | null;
  start: string;
  end: string;
  person: string;
  designation: string;
  source: string;
}): Promise<{ total: number; logs: Row[] }> {
  const where = logFilters(input);
  const totalRows = asRows(await prisma.$queryRaw`SELECT COUNT(*) AS c FROM access_logs l ${where}`);
  const found = asRows(await prisma.$queryRaw`
    ${LOG_SELECT} ${LOG_JOINS} ${where}
    ORDER BY l.timestamp DESC
    LIMIT ${input.limit} OFFSET ${input.offset}
  `);
  const matcher = await currentMatcher();
  return { total: Number(totalRows[0]?.c || 0), logs: found.map((row) => shapeLog(row, matcher)) };
}

export async function accessLog(id: number): Promise<Row | null> {
  const found = asRows(await prisma.$queryRaw`
    ${LOG_SELECT} ${LOG_JOINS} WHERE l.id = ${id}
  `);
  if (!found[0]) return null;
  return shapeLog(found[0], await currentMatcher());
}

const PERSON_EXPR = Prisma.raw(`
  CASE
    WHEN LOWER(l.name) = 'unknown' OR LOWER(l.employee_key) = 'unknown' THEN 'unknown'
    WHEN l.employee_key != '' THEN LOWER(l.employee_key)
    ELSE LOWER(REPLACE(l.name, ' ', '_'))
  END
`);

function personWhere(start: string, end: string, search: string): Prisma.Sql {
  const parts: Prisma.Sql[] = [Prisma.sql`l.${ACCESS_ONLY}`];
  if (start) parts.push(Prisma.sql`l.timestamp >= ${start}`);
  if (end) parts.push(Prisma.sql`l.timestamp <= ${end}`);
  const q = search.trim();
  if (q) {
    parts.push(Prisma.sql`(l.name LIKE ${"%" + q + "%"} OR l.employee_key LIKE ${"%" + q.toLowerCase().replace(/ /g, "_") + "%"})`);
  }
  return Prisma.sql`WHERE ${Prisma.join(parts, " AND ")}`;
}

export async function personSummaries(input: {
  limit: number;
  offset: number;
  start: string;
  end: string;
  search: string;
}): Promise<{ total: number; people: Row[] }> {
  const where = personWhere(input.start, input.end, input.search);
  const totalRows = asRows(await prisma.$queryRaw`
    SELECT COUNT(*) AS c FROM (
      SELECT 1 FROM access_logs l ${where} GROUP BY ${PERSON_EXPR}
    ) grouped
  `);
  const found = asRows(await prisma.$queryRaw`
    WITH base AS (
      SELECT ${PERSON_EXPR} AS person_key, l.name, l.access_status, l.timestamp,
        COALESCE(zn.name, NULLIF(l.zone_name, ''), czn.name, NULLIF(c.zone_name, ''), l.gate, '') AS zone_resolved
      FROM access_logs l
      LEFT JOIN cameras c ON l.camera_id = c.id
      LEFT JOIN zones zn ON zn.id = l.zone_id
      LEFT JOIN zones czn ON czn.id = c.zone_id
      ${where}
    ),
    latest AS (
      SELECT person_key, zone_resolved AS last_zone FROM (
        SELECT person_key, zone_resolved,
          ROW_NUMBER() OVER (PARTITION BY person_key ORDER BY timestamp DESC) AS rn
        FROM base
      ) ranked
      WHERE rn = 1
    )
    SELECT b.person_key,
      MAX(b.name) AS display_name,
      COUNT(*) AS total_entries,
      SUM(CASE WHEN b.access_status = 'authorized' THEN 1 ELSE 0 END) AS authorized_entries,
      SUM(CASE WHEN b.access_status = 'unauthorized' THEN 1 ELSE 0 END) AS zone_violations,
      SUM(CASE WHEN b.access_status = 'missing' THEN 1 ELSE 0 END) AS unknown_entries,
      MAX(b.timestamp) AS last_entry,
      MAX(lt.last_zone) AS last_zone,
      string_agg(DISTINCT b.zone_resolved, ',') AS zones_visited
    FROM base b
    JOIN latest lt ON lt.person_key = b.person_key
    GROUP BY b.person_key
    ORDER BY last_entry DESC
    LIMIT ${input.limit} OFFSET ${input.offset}
  `);
  const people = found.map((row) => {
    const zones = String(row.zones_visited || "").split(",").filter(Boolean);
    delete row.zones_visited;
    row.zones_visited = zones;
    row.total_entries = Number(row.total_entries || 0);
    row.authorized_entries = Number(row.authorized_entries || 0);
    row.zone_violations = Number(row.zone_violations || 0);
    row.unknown_entries = Number(row.unknown_entries || 0);
    return row;
  });
  return { total: Number(totalRows[0]?.c || 0), people };
}

export async function personHistory(input: {
  personKey: string;
  limit: number;
  offset: number;
  start: string;
  end: string;
}): Promise<{ total: number; person_key: string; logs: Row[] }> {
  const key = input.personKey.trim().toLowerCase();
  const parts: Prisma.Sql[] = [
    Prisma.sql`(
      (LOWER(l.employee_key) = ${key} AND ${key} != 'unknown')
      OR (LOWER(REPLACE(l.name, ' ', '_')) = ${key} AND ${key} != 'unknown')
      OR (${key} = 'unknown' AND (LOWER(l.name) = 'unknown' OR LOWER(l.employee_key) = 'unknown'))
    )`,
  ];
  if (input.start) parts.push(Prisma.sql`l.timestamp >= ${input.start}`);
  if (input.end) parts.push(Prisma.sql`l.timestamp <= ${input.end}`);
  const where = Prisma.sql`WHERE ${Prisma.join(parts, " AND ")}`;
  const totalRows = asRows(await prisma.$queryRaw`SELECT COUNT(*) AS c FROM access_logs l ${where}`);
  const found = asRows(await prisma.$queryRaw`
    SELECT l.*,
      COALESCE(zn.name, NULLIF(l.zone_name, ''), czn.name, NULLIF(c.zone_name, ''), '') AS zone_name_resolved,
      c.name AS camera_name,
      c.gate_label AS camera_gate_label
    FROM access_logs l
    LEFT JOIN cameras c ON l.camera_id = c.id
    LEFT JOIN zones zn ON zn.id = l.zone_id
    LEFT JOIN zones czn ON czn.id = c.zone_id
    ${where}
    ORDER BY l.timestamp DESC
    LIMIT ${input.limit} OFFSET ${input.offset}
  `);
  return {
    total: Number(totalRows[0]?.c || 0),
    person_key: key,
    logs: found.map((row) => {
      useResolvedZone(row);
      return row;
    }),
  };
}

export async function chartRange(start: string, end: string, granularity: string, bucketMinutes: number | null): Promise<Row[]> {
  const parts: Prisma.Sql[] = [];
  if (start) parts.push(Prisma.sql`timestamp >= ${start}`);
  if (end) parts.push(Prisma.sql`timestamp <= ${end}`);
  parts.push(ACCESS_ONLY);
  const where = Prisma.sql`WHERE ${Prisma.join(parts, " AND ")}`;
  const bucket = bucketMinutes && bucketMinutes > 0
    ? Prisma.raw(`to_char(to_timestamp(FLOOR(EXTRACT(EPOCH FROM timestamp::timestamptz) / ${Math.max(60, Math.trunc(bucketMinutes) * 60)}) * ${Math.max(60, Math.trunc(bucketMinutes) * 60)}), 'YYYY-MM-DD HH24:MI:SS')`)
    : Prisma.raw(`substr(timestamp, 1, ${granularity === "hour" ? 13 : 10})`);
  const found = asRows(await prisma.$queryRaw`
    SELECT ${bucket} AS bucket,
      COUNT(*) AS events,
      SUM(CASE WHEN access_status = 'authorized' THEN 1 ELSE 0 END) AS authorized,
      SUM(CASE WHEN access_status = 'unauthorized' THEN 1 ELSE 0 END) AS unauthorized,
      SUM(CASE WHEN access_status = 'missing' THEN 1 ELSE 0 END) AS missing
    FROM access_logs
    ${where}
    GROUP BY bucket
    ORDER BY bucket
  `);
  return found.map((row) => ({
    bucket: row.bucket,
    events: Number(row.events || 0),
    authorized: Number(row.authorized || 0),
    unauthorized: Number(row.unauthorized || 0),
    missing: Number(row.missing || 0),
  }));
}

export async function dailyChart(days: number): Promise<Row[]> {
  const cutoff = new Date(Date.now() - days * 86400_000).toISOString().slice(0, 10);
  const found = asRows(await prisma.$queryRaw`
    SELECT substr(timestamp, 1, 10) AS day, COUNT(*) AS events
    FROM access_logs
    WHERE timestamp >= ${cutoff}
    GROUP BY day
    ORDER BY day
  `);
  return found.map((row) => ({ date: row.day, events: Number(row.events || 0) }));
}

export async function rangeSummary(start: string, end: string): Promise<Row> {
  const parts: Prisma.Sql[] = [];
  if (start) parts.push(Prisma.sql`timestamp >= ${start}`);
  if (end) parts.push(Prisma.sql`timestamp <= ${end}`);
  parts.push(ACCESS_ONLY);
  const where = Prisma.sql`WHERE ${Prisma.join(parts, " AND ")}`;
  const found = asRows(await prisma.$queryRaw`
    SELECT COUNT(*) AS total,
      SUM(CASE WHEN access_status = 'authorized' THEN 1 ELSE 0 END) AS authorized,
      SUM(CASE WHEN access_status = 'unauthorized' THEN 1 ELSE 0 END) AS unauthorized,
      SUM(CASE WHEN access_status = 'missing' THEN 1 ELSE 0 END) AS missing
    FROM access_logs
    ${where}
  `);
  const row = found[0] || {};
  const peopleParts = [...parts, Prisma.sql`access_status = 'authorized'`, Prisma.sql`LOWER(name) != 'unknown'`];
  const peopleWhere = Prisma.sql`WHERE ${Prisma.join(peopleParts, " AND ")}`;
  const people = asRows(await prisma.$queryRaw`
    SELECT COUNT(DISTINCT
      CASE
        WHEN employee_key != '' AND LOWER(employee_key) != 'unknown' THEN LOWER(employee_key)
        ELSE LOWER(REPLACE(name, ' ', '_'))
      END
    ) AS c
    FROM access_logs
    ${peopleWhere}
  `);
  return {
    total: Number(row.total || 0),
    authorized: Number(row.authorized || 0),
    unauthorized: Number(row.unauthorized || 0),
    missing: Number(row.missing || 0),
    unique_people: Number(people[0]?.c || 0),
  };
}

function clipWhere(input: {
  cameraId: number | null;
  search: string;
  person: string;
  start: string;
  end: string;
  status: string;
  designation: string;
  flag: string;
}): Prisma.Sql {
  const parts: Prisma.Sql[] = [Prisma.sql`c.status = 'ready'`];
  if (input.cameraId != null) parts.push(Prisma.sql`c.camera_id = ${input.cameraId}`);
  if (input.start) parts.push(Prisma.sql`c.start_ts >= ${input.start}`);
  if (input.end) parts.push(Prisma.sql`c.start_ts <= ${input.end}`);
  const statusMap: Record<string, string> = {
    granted: "authorized",
    denied: "missing",
    zone_violation: "unauthorized",
    fire: "fire",
    smoke: "smoke",
  };
  if (input.status === "access") {
    parts.push(Prisma.sql`EXISTS (SELECT 1 FROM access_logs l3 WHERE l3.clip_id = c.id AND l3.${ACCESS_ONLY})`);
  } else if (input.status === "shutter") {
    parts.push(Prisma.sql`EXISTS (SELECT 1 FROM access_logs l3 WHERE l3.clip_id = c.id AND l3.${SHUTTER_ONLY})`);
  } else if (statusMap[input.status]) {
    parts.push(Prisma.sql`EXISTS (SELECT 1 FROM access_logs l3 WHERE l3.clip_id = c.id AND l3.access_status = ${statusMap[input.status]})`);
  }
  const needle = (input.person || input.search).trim().toLowerCase();
  if (needle) {
    const like = `%${needle}%`;
    parts.push(Prisma.sql`EXISTS (SELECT 1 FROM access_logs l2 WHERE l2.clip_id = c.id AND (LOWER(l2.name) LIKE ${like} OR LOWER(l2.employee_key) LIKE ${like}))`);
  }
  const designation = input.designation.trim();
  if (designation) {
    parts.push(Prisma.sql`EXISTS (SELECT 1 FROM access_logs l4 WHERE l4.clip_id = c.id AND l4.employee_key IN (SELECT employee_name FROM employee_designations WHERE designation = ${designation}))`);
  }
  const flag = (input.flag || "").trim().toLowerCase();
  if (flag && flag !== "all") {
    if (flag === "any") {
      parts.push(Prisma.sql`(c.hazard_flags != '' OR EXISTS (SELECT 1 FROM access_logs l5 WHERE l5.clip_id = c.id AND l5.access_status IN ('fire','smoke')))`);
    } else if (flag === "fire" || flag === "smoke") {
      parts.push(Prisma.sql`(c.hazard_flags LIKE ${`%,${flag},%`} OR EXISTS (SELECT 1 FROM access_logs l5 WHERE l5.clip_id = c.id AND l5.access_status = ${flag}))`);
    } else {
      parts.push(Prisma.sql`c.hazard_flags LIKE ${`%,${flag},%`}`);
    }
  }
  return Prisma.sql`WHERE ${Prisma.join(parts, " AND ")}`;
}

export async function listClips(input: {
  limit: number;
  offset: number;
  cameraId: number | null;
  search: string;
  person: string;
  start: string;
  end: string;
  status: string;
  designation: string;
  flag: string;
}): Promise<{ clips: Row[]; total: number }> {
  const where = clipWhere(input);
  const totalRows = asRows(await prisma.$queryRaw`SELECT COUNT(*) AS c FROM clips c ${where}`);
  const found = asRows(await prisma.$queryRaw`
    WITH page AS (
      SELECT c.id, c.camera_id, c.start_ts, c.end_ts, c.duration_ms, c.frame_count, c.path, c.poster,
             c.caption, c.caption_status
      FROM clips c
      ${where}
      ORDER BY c.start_ts DESC
      LIMIT ${input.limit} OFFSET ${input.offset}
    ),
    agg AS (
      SELECT clip_id,
        COUNT(*) AS detections,
        SUM(CASE WHEN access_status = 'authorized' THEN 1 ELSE 0 END) AS authorized_count,
        SUM(CASE WHEN access_status = 'unauthorized' THEN 1 ELSE 0 END) AS unauthorized_count,
        SUM(CASE WHEN access_status = 'missing' THEN 1 ELSE 0 END) AS missing_count,
        string_agg(DISTINCT name, ',') AS names
      FROM access_logs
      WHERE clip_id IN (SELECT id FROM page)
      GROUP BY clip_id
    )
    SELECT p.*,
      cam.name AS camera_name, cam.gate_label AS camera_gate_label,
      COALESCE(agg.detections, 0) AS detections,
      COALESCE(agg.authorized_count, 0) AS authorized_count,
      COALESCE(agg.unauthorized_count, 0) AS unauthorized_count,
      COALESCE(agg.missing_count, 0) AS missing_count,
      COALESCE(agg.names, '') AS names
    FROM page p
    LEFT JOIN cameras cam ON cam.id = p.camera_id
    LEFT JOIN agg ON agg.clip_id = p.id
    ORDER BY p.start_ts DESC
  `);
  const matcher = await currentMatcher();
  const clips = found.map((row) => {
    const names = String(row.names || "").split(",").filter(Boolean);
    delete row.names;
    row.names = names;
    const authorized = Number(row.authorized_count || 0);
    const unauthorized = Number(row.unauthorized_count || 0);
    const missing = Number(row.missing_count || 0);
    row.authorized_count = authorized;
    row.unauthorized_count = unauthorized;
    row.missing_count = missing;
    row.detections = Number(row.detections || 0);
    row.description = describeClip({
      names,
      authorizedCount: authorized,
      unauthorizedCount: unauthorized,
      missingCount: missing,
      gateLabel: String(row.camera_gate_label || ""),
      cameraName: String(row.camera_name || ""),
    });
    row.caption = String(row.caption || "");
    row.caption_status = String(row.caption_status || "pending");
    row.flags = matcher.flagsFor({ caption: String(row.caption), names });
    return row;
  });
  return { clips, total: Number(totalRows[0]?.c || 0) };
}

export async function alerts(includeDismissed: boolean, limit: number, offset: number): Promise<Row[]> {
  return prisma.alerts.findMany({
    where: includeDismissed ? undefined : { dismissed: 0 },
    orderBy: { timestamp: "desc" },
    take: limit,
    skip: offset,
  }) as Promise<Row[]>;
}

export async function countAlerts(includeDismissed: boolean): Promise<number> {
  return prisma.alerts.count({ where: includeDismissed ? undefined : { dismissed: 0 } });
}

export async function dismissAlert(id: bigint): Promise<void> {
  await prisma.alerts.updateMany({ where: { id }, data: { dismissed: 1 } });
}

export async function dashboardStats(): Promise<Row> {
  const now = new Date();
  const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
  const [eventsToday, openAlerts, totalCameras, live] = await Promise.all([
    prisma.access_logs.count({ where: { timestamp: { gte: `${today} 00:00:00` } } }),
    prisma.alerts.count({ where: { dismissed: 0 } }),
    prisma.cameras.count(),
    visionFetch("/internal/cameras/live")
      .then(async (res) => (res.ok ? ((await res.json()) as { live?: Record<string, boolean> }) : null))
      .catch(() => null),
  ]);
  const online = live?.live ? Object.values(live.live).filter(Boolean).length : 0;
  return {
    enrolled_count: listEnrolledNames().length,
    events_today: eventsToday,
    active_cameras: online,
    total_cameras: totalCameras,
    open_alerts: openAlerts,
  };
}
