import { Prisma } from "@prisma/client";
import { utcNow } from "@/lib/api-guard";
import { prisma } from "@/lib/prisma";
import { normalizePlate, validatePlate } from "@/lib/plate-normalize";

export const VEHICLE_STATUSES = ["active", "inactive"] as const;
export const LIFTER_STATUSES = ["active", "inactive"] as const;
export const VEHICLE_DECISIONS = ["authorized", "denied", "unauthorized", "review_required"] as const;
export const LIFTER_DECISIONS = ["authorized", "zone_violation", "denied", "unauthorized", "review_required"] as const;

const VEHICLE_EDITABLE = ["owner_name", "vehicle_type", "color", "status", "notes"] as const;
const LIFTER_EDITABLE = ["name", "lifter_type", "status", "notes"] as const;

function statusList(values: readonly string[]): string {
  return `(${values.map((v) => `'${v}'`).join(", ")})`;
}

export function badStatus(kind: "Invalid" | "invalid", status: string, values: readonly string[], period: boolean): string {
  return `${kind} status '${status}'; expected one of ${statusList(values)}${period ? "." : ""}`;
}

type Row = Record<string, unknown>;

function rows<T>(value: T): Row[] {
  return value as unknown as Row[];
}

export async function listVehicles(search: string, status: string, vehicleType: string): Promise<Row[]> {
  const and: Prisma.vehiclesWhereInput[] = [];
  const q = search.trim();
  if (q) {
    const norm = normalizePlate(q);
    and.push({
      OR: [
        { plate_number: { contains: q } },
        { plate_normalized: { contains: norm } },
        { owner_name: { contains: q } },
      ],
    });
  }
  if (status) and.push({ status });
  if (vehicleType) and.push({ vehicle_type: vehicleType });
  return prisma.vehicles.findMany({
    where: and.length ? { AND: and } : undefined,
    orderBy: { id: "desc" },
  }) as Promise<Row[]>;
}

export async function vehicleTypes(): Promise<string[]> {
  const rowsFound = await prisma.vehicles.findMany({
    where: { vehicle_type: { not: "" } },
    distinct: ["vehicle_type"],
    select: { vehicle_type: true },
  });
  return rowsFound
    .map((row) => row.vehicle_type.trim())
    .filter(Boolean)
    .sort((a, b) => a.localeCompare(b, undefined, { sensitivity: "base" }));
}

export async function vehicleByPlate(plate: string): Promise<Row | null> {
  const normalized = normalizePlate(plate);
  if (!normalized) return null;
  return prisma.vehicles.findUnique({ where: { plate_normalized: normalized } }) as Promise<Row | null>;
}

export async function getVehicle(id: bigint): Promise<Row | null> {
  return prisma.vehicles.findUnique({ where: { id } }) as Promise<Row | null>;
}

export async function createVehicle(input: {
  plate_number: string;
  owner_name: string;
  vehicle_type: string;
  color: string;
  status: string;
  notes: string;
}): Promise<Row> {
  const plate = (input.plate_number || "").trim();
  const checked = validatePlate(plate);
  if (!checked.normalized) throw new Error("Plate number is required.");
  if (!VEHICLE_STATUSES.includes(input.status as (typeof VEHICLE_STATUSES)[number])) {
    throw new Error(badStatus("invalid", input.status, VEHICLE_STATUSES, false));
  }
  const now = utcNow();
  try {
    return await prisma.vehicles.create({
      data: {
        plate_number: plate,
        plate_normalized: checked.normalized,
        owner_name: input.owner_name.trim(),
        vehicle_type: input.vehicle_type.trim(),
        color: input.color.trim(),
        plate_format: checked.formatId,
        status: input.status,
        notes: input.notes.trim(),
        created_at: now,
        updated_at: now,
      },
    }) as Row;
  } catch (err) {
    if (err instanceof Prisma.PrismaClientKnownRequestError && err.code === "P2002") {
      throw new Error(`Plate '${plate}' is already registered.`);
    }
    throw err;
  }
}

export async function updateVehicle(id: bigint, fields: Record<string, unknown>): Promise<Row | null> {
  const data: Prisma.vehiclesUpdateInput = {};
  for (const key of VEHICLE_EDITABLE) {
    if (fields[key] != null) data[key] = String(fields[key]).trim();
  }
  if (typeof data.status === "string" && !VEHICLE_STATUSES.includes(data.status as (typeof VEHICLE_STATUSES)[number])) {
    throw new Error(badStatus("invalid", String(data.status), VEHICLE_STATUSES, false));
  }
  if (fields.plate_number != null) {
    const plate = String(fields.plate_number).trim();
    const checked = validatePlate(plate);
    if (!checked.normalized) throw new Error("Plate number is required.");
    const dupe = await prisma.vehicles.findFirst({
      where: { plate_normalized: checked.normalized, NOT: { id } },
      select: { id: true },
    });
    if (dupe) throw new Error(`Plate '${plate}' is already registered to another vehicle.`);
    data.plate_number = plate;
    data.plate_normalized = checked.normalized;
    data.plate_format = checked.formatId;
  }
  const existing = await prisma.vehicles.findUnique({ where: { id } });
  if (!existing) return null;
  if (!Object.keys(data).length) return existing as Row;
  data.updated_at = utcNow();
  try {
    return await prisma.vehicles.update({ where: { id }, data }) as Row;
  } catch (err) {
    if (err instanceof Prisma.PrismaClientKnownRequestError && err.code === "P2002") {
      throw new Error(`Plate '${String(data.plate_number || "")}' is already registered to another vehicle.`);
    }
    throw err;
  }
}

export async function deleteVehicle(id: bigint): Promise<void> {
  await prisma.vehicles.deleteMany({ where: { id } });
}

export async function setVehiclePhotoExt(id: bigint, ext: string): Promise<void> {
  await prisma.vehicles.updateMany({ where: { id }, data: { photo_ext: ext, updated_at: utcNow() } });
}

function presentVehicle(row: Row): Row {
  const out = { ...row };
  if (out.zone_name_live) out.zone_name = out.zone_name_live;
  if (out.owner_name_live) out.owner_name = out.owner_name_live;
  if (out.vehicle_type_live) out.vehicle_type = out.vehicle_type_live;
  if (out.plate_number_live) out.plate_number = out.plate_number_live;
  delete out.zone_name_live;
  delete out.owner_name_live;
  delete out.vehicle_type_live;
  delete out.plate_number_live;
  return out;
}

function vehicleEventWhere(input: {
  decision: string;
  search: string;
  cameraId: number | null;
  start: string;
  end: string;
}): Prisma.Sql {
  const parts: Prisma.Sql[] = [];
  if ((VEHICLE_DECISIONS as readonly string[]).includes(input.decision)) {
    parts.push(Prisma.sql`e.decision = ${input.decision}`);
  }
  const q = input.search.trim();
  if (q) {
    const norm = normalizePlate(q);
    const like = `%${q}%`;
    parts.push(Prisma.sql`(e.plate_number LIKE ${like} OR e.plate_normalized LIKE ${"%" + norm + "%"} OR e.owner_name LIKE ${like} OR v.owner_name LIKE ${like} OR v.plate_number LIKE ${like})`);
  }
  if (input.cameraId != null) parts.push(Prisma.sql`e.camera_id = ${input.cameraId}`);
  if (input.start) parts.push(Prisma.sql`e.timestamp >= ${input.start}`);
  if (input.end) parts.push(Prisma.sql`e.timestamp <= ${input.end}`);
  return parts.length ? Prisma.sql`WHERE ${Prisma.join(parts, " AND ")}` : Prisma.empty;
}

const VEHICLE_EVENT_FROM = Prisma.sql`
  FROM vehicle_access_logs e
  LEFT JOIN vehicles v ON v.id = e.vehicle_id
  LEFT JOIN zones zn ON zn.id = e.zone_id
`;
const VEHICLE_EVENT_SELECT = Prisma.sql`
  SELECT e.*,
    COALESCE(zn.name, NULLIF(e.zone_name, '')) AS zone_name_live,
    COALESCE(v.owner_name, e.owner_name) AS owner_name_live,
    COALESCE(NULLIF(v.vehicle_type, ''), e.vehicle_type) AS vehicle_type_live,
    COALESCE(v.plate_number, e.plate_number) AS plate_number_live
`;

export async function listVehicleEvents(input: {
  limit: number;
  offset: number;
  decision: string;
  search: string;
  cameraId: number | null;
  start: string;
  end: string;
}): Promise<{ items: Row[]; total: number }> {
  const where = vehicleEventWhere(input);
  const totalRows = rows(await prisma.$queryRaw`
    SELECT COUNT(*) AS c ${VEHICLE_EVENT_FROM} ${where}
  `);
  const found = rows(await prisma.$queryRaw`
    ${VEHICLE_EVENT_SELECT} ${VEHICLE_EVENT_FROM} ${where}
    ORDER BY e.id DESC LIMIT ${input.limit} OFFSET ${input.offset}
  `);
  return { items: found.map(presentVehicle), total: Number(totalRows[0]?.c || 0) };
}

export async function getVehicleEvent(id: number): Promise<Row | null> {
  const found = rows(await prisma.$queryRaw`
    ${VEHICLE_EVENT_SELECT} ${VEHICLE_EVENT_FROM} WHERE e.id = ${id}
  `);
  return found[0] ? presentVehicle(found[0]) : null;
}

export async function vehicleEventSummary(hours: number): Promise<Record<string, number>> {
  const cutoff = new Date(Date.now() - hours * 3600_000).toISOString().slice(0, 19).replace("T", " ");
  const found = rows(await prisma.$queryRaw`
    SELECT decision, COUNT(*) AS c FROM vehicle_access_logs
    WHERE timestamp >= ${cutoff} GROUP BY decision
  `);
  const out: Record<string, number> = {};
  for (const decision of VEHICLE_DECISIONS) out[decision] = 0;
  for (const row of found) {
    const key = String(row.decision || "");
    if (key in out) out[key] = Number(row.c || 0);
  }
  out.total = VEHICLE_DECISIONS.reduce((sum, key) => sum + out[key], 0);
  return out;
}

export async function listLifters(search: string, status: string, lifterType: string): Promise<Row[]> {
  const and: Prisma.liftersWhereInput[] = [];
  const q = search.trim();
  if (q) and.push({ OR: [{ tag_number: { contains: q } }, { name: { contains: q } }] });
  if (status) and.push({ status });
  if (lifterType) and.push({ lifter_type: lifterType });
  return prisma.lifters.findMany({
    where: and.length ? { AND: and } : undefined,
    orderBy: { id: "desc" },
  }) as Promise<Row[]>;
}

export async function lifterTypes(): Promise<string[]> {
  const rowsFound = await prisma.lifters.findMany({
    where: { lifter_type: { not: "" } },
    distinct: ["lifter_type"],
    select: { lifter_type: true },
  });
  return rowsFound
    .map((row) => row.lifter_type.trim())
    .filter(Boolean)
    .sort((a, b) => a.localeCompare(b, undefined, { sensitivity: "base" }));
}

export async function getLifter(id: bigint): Promise<Row | null> {
  return prisma.lifters.findUnique({ where: { id } }) as Promise<Row | null>;
}

export async function lifterZones(lifterId: number): Promise<Row[]> {
  return rows(await prisma.$queryRaw`
    SELECT z.id, z.name, z.description
    FROM lifter_zones lz
    JOIN zones z ON lz.zone_id = z.id
    WHERE lz.lifter_id = ${lifterId}
    ORDER BY z.name
  `);
}

async function nextLifterNumber(tx: Prisma.TransactionClient): Promise<number> {
  const usedRows = await tx.lifters.findMany({ select: { tag_normalized: true } });
  const used = new Set<number>();
  for (const row of usedRows) {
    const n = Number(row.tag_normalized);
    if (Number.isInteger(n)) used.add(n);
  }
  let n = 1;
  while (used.has(n)) n += 1;
  return n;
}

export async function createLifter(input: {
  name: string;
  lifter_type: string;
  status: string;
  notes: string;
  zone_ids: number[];
}): Promise<Row> {
  if (!LIFTER_STATUSES.includes(input.status as (typeof LIFTER_STATUSES)[number])) {
    throw new Error(badStatus("invalid", input.status, LIFTER_STATUSES, false));
  }
  const now = utcNow();
  for (let attempt = 0; attempt < 5; attempt++) {
    try {
      return await prisma.$transaction(async (tx) => {
        const n = await nextLifterNumber(tx);
        const tag = String(n).padStart(3, "0");
        const created = await tx.lifters.create({
          data: {
            tag_number: tag,
            tag_normalized: tag,
            qr_payload: `VAI-LFT:${tag}`,
            name: input.name.trim(),
            lifter_type: input.lifter_type.trim(),
            status: input.status,
            notes: input.notes.trim(),
            created_at: now,
            updated_at: now,
          },
        });
        if (input.zone_ids.length) {
          await tx.lifter_zones.createMany({
            data: input.zone_ids.map((zoneId) => ({
              lifter_id: Number(created.id),
              zone_id: zoneId,
              assigned_at: now,
            })),
            skipDuplicates: true,
          });
        }
        return created as Row;
      });
    } catch (err) {
      if (err instanceof Prisma.PrismaClientKnownRequestError && err.code === "P2002" && attempt < 4) continue;
      throw err;
    }
  }
  throw new Error("Could not allocate a lifter tag.");
}

export async function updateLifter(id: bigint, fields: Record<string, unknown>): Promise<Row | null> {
  const data: Prisma.liftersUpdateInput = {};
  for (const key of LIFTER_EDITABLE) {
    if (fields[key] != null) data[key] = String(fields[key]).trim();
  }
  if (typeof data.status === "string" && !LIFTER_STATUSES.includes(data.status as (typeof LIFTER_STATUSES)[number])) {
    throw new Error(badStatus("invalid", String(data.status), LIFTER_STATUSES, false));
  }
  const existing = await prisma.lifters.findUnique({ where: { id } });
  if (!existing) return null;
  if (!Object.keys(data).length) return existing as Row;
  data.updated_at = utcNow();
  return prisma.lifters.update({ where: { id }, data }) as Promise<Row>;
}

export async function setLifterZones(lifterId: number, zoneIds: number[]): Promise<void> {
  const now = utcNow();
  await prisma.$transaction(async (tx) => {
    await tx.lifter_zones.deleteMany({ where: { lifter_id: lifterId } });
    if (zoneIds.length) {
      await tx.lifter_zones.createMany({
        data: zoneIds.map((zoneId) => ({ lifter_id: lifterId, zone_id: zoneId, assigned_at: now })),
        skipDuplicates: true,
      });
    }
  });
}

export async function deleteLifter(id: bigint): Promise<void> {
  const lifterId = Number(id);
  await prisma.$transaction([
    prisma.lifter_zones.deleteMany({ where: { lifter_id: lifterId } }),
    prisma.lifters.deleteMany({ where: { id } }),
  ]);
}

export async function setLifterPhotoExt(id: bigint, ext: string): Promise<void> {
  await prisma.lifters.updateMany({ where: { id }, data: { photo_ext: ext, updated_at: utcNow() } });
}

function presentLifter(row: Row): Row {
  const out = { ...row };
  if (out.zone_name_live) out.zone_name = out.zone_name_live;
  if (out.name_live) out.name = out.name_live;
  if (out.lifter_type_live) out.lifter_type = out.lifter_type_live;
  delete out.zone_name_live;
  delete out.name_live;
  delete out.lifter_type_live;
  return out;
}

function lifterEventWhere(input: {
  decision: string;
  search: string;
  cameraId: number | null;
  start: string;
  end: string;
}): Prisma.Sql {
  const parts: Prisma.Sql[] = [];
  if ((LIFTER_DECISIONS as readonly string[]).includes(input.decision)) {
    parts.push(Prisma.sql`e.decision = ${input.decision}`);
  }
  const q = input.search.trim();
  if (q) {
    const like = `%${q}%`;
    parts.push(Prisma.sql`(e.tag_number LIKE ${like} OR e.name LIKE ${like} OR lf.name LIKE ${like})`);
  }
  if (input.cameraId != null) parts.push(Prisma.sql`e.camera_id = ${input.cameraId}`);
  if (input.start) parts.push(Prisma.sql`e.timestamp >= ${input.start}`);
  if (input.end) parts.push(Prisma.sql`e.timestamp <= ${input.end}`);
  return parts.length ? Prisma.sql`WHERE ${Prisma.join(parts, " AND ")}` : Prisma.empty;
}

const LIFTER_EVENT_FROM = Prisma.sql`
  FROM lifter_access_logs e
  LEFT JOIN lifters lf ON lf.id = e.lifter_id
  LEFT JOIN zones zn ON zn.id = e.zone_id
`;
const LIFTER_EVENT_SELECT = Prisma.sql`
  SELECT e.*,
    COALESCE(zn.name, NULLIF(e.zone_name, '')) AS zone_name_live,
    COALESCE(NULLIF(lf.name, ''), e.name) AS name_live,
    COALESCE(NULLIF(lf.lifter_type, ''), e.lifter_type) AS lifter_type_live
`;

export async function listLifterEvents(input: {
  limit: number;
  offset: number;
  decision: string;
  search: string;
  cameraId: number | null;
  start: string;
  end: string;
}): Promise<{ items: Row[]; total: number }> {
  const where = lifterEventWhere(input);
  const totalRows = rows(await prisma.$queryRaw`
    SELECT COUNT(*) AS c ${LIFTER_EVENT_FROM} ${where}
  `);
  const found = rows(await prisma.$queryRaw`
    ${LIFTER_EVENT_SELECT} ${LIFTER_EVENT_FROM} ${where}
    ORDER BY e.id DESC LIMIT ${input.limit} OFFSET ${input.offset}
  `);
  return { items: found.map(presentLifter), total: Number(totalRows[0]?.c || 0) };
}

export async function getLifterEvent(id: number): Promise<Row | null> {
  const found = rows(await prisma.$queryRaw`
    ${LIFTER_EVENT_SELECT} ${LIFTER_EVENT_FROM} WHERE e.id = ${id}
  `);
  return found[0] ? presentLifter(found[0]) : null;
}

export async function lifterEventSummary(hours: number): Promise<Record<string, number>> {
  const cutoff = new Date(Date.now() - hours * 3600_000).toISOString().slice(0, 19).replace("T", " ");
  const found = rows(await prisma.$queryRaw`
    SELECT decision, COUNT(*) AS c FROM lifter_access_logs
    WHERE timestamp >= ${cutoff} GROUP BY decision
  `);
  const out: Record<string, number> = {};
  for (const decision of LIFTER_DECISIONS) out[decision] = 0;
  for (const row of found) {
    const key = String(row.decision || "");
    if (key in out) out[key] = Number(row.c || 0);
  }
  out.total = LIFTER_DECISIONS.reduce((sum, key) => sum + out[key], 0);
  return out;
}

export function plateFields(raw: string) {
  return validatePlate(raw);
}
