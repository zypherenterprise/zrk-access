import fs from "node:fs";
import path from "node:path";
import type { Prisma } from "@prisma/client";
import { visionFetch } from "@/lib/vision-proxy";
import { prisma, jsonSafe } from "@/lib/prisma";
import { utcNow } from "@/lib/api-guard";

const DETECTION_MODES = ["face", "fire", "off"] as const;
const AUTH_MODES = new Set(["camera_relay", "zkteco", "surveillance"]);
const AUTO_DEVICE = /^CAM-(\d+)$/i;
const FACE_FIRE_MSG =
  "Face Recognition and Fire & Smoke cannot both be on for the same camera — turn one off first.";

type Tx = Prisma.TransactionClient;

export class HttpError extends Error {
  status: number;
  constructor(status: number, detail: string) {
    super(detail);
    this.status = status;
  }
}

function detail(err: unknown): { detail: string; status: number } {
  if (err instanceof HttpError) return { detail: err.message, status: err.status };
  return { detail: err instanceof Error ? err.message : "error", status: 400 };
}

export function errorJson(err: unknown): { body: { detail: string }; status: number } {
  const d = detail(err);
  return { body: { detail: d.detail }, status: d.status };
}

function rtspParts(url: string): { scheme: string; user: string | null; password: string | null; rest: string } | null {
  const m = /^([a-zA-Z][a-zA-Z0-9+.-]*:\/\/)([^/?#]*)(.*)$/.exec((url || "").trim());
  if (!m) return null;
  const scheme = m[1];
  const authority = m[2];
  const tail = m[3];
  if (!authority.includes("@")) return { scheme, user: null, password: null, rest: authority + tail };
  const at = authority.lastIndexOf("@");
  const userinfo = authority.slice(0, at);
  const host = authority.slice(at + 1);
  const colon = userinfo.indexOf(":");
  if (colon >= 0) {
    return { scheme, user: userinfo.slice(0, colon), password: userinfo.slice(colon + 1), rest: host + tail };
  }
  return { scheme, user: userinfo, password: null, rest: host + tail };
}

export function redactRtspPassword(url: string | null | undefined): string | null {
  if (!url) return url ?? null;
  const parts = rtspParts(url);
  if (!parts || !parts.user || !parts.password) return url;
  return `${parts.scheme}${parts.user}@${parts.rest}`;
}

function keepStoredRtspPassword(incoming: string | null, stored: string | null): string | null {
  if (!incoming || !stored) return incoming;
  const inc = rtspParts(incoming);
  const sto = rtspParts(stored);
  if (!inc || !sto) return incoming;
  if (inc.password || !sto.password || inc.user == null) return incoming;
  return `${inc.scheme}${inc.user}:${sto.password}@${inc.rest}`;
}

function normalizeRtspUrl(raw: string | null | undefined): string | null {
  if (raw == null) return null;
  const s = String(raw).trim();
  if (!s) return null;
  if (/^\d+$/.test(s)) return s;
  const m = /^([a-zA-Z][a-zA-Z0-9+.-]*):\/\/([^/?#]*)/.exec(s);
  if (!m) {
    throw new HttpError(
      400,
      `Stream URL must start with rtsp:// (got ${JSON.stringify(s.slice(0, 24))}). Use the IP/username/password fields instead of typing a URL by hand.`,
    );
  }
  const scheme = m[1].toLowerCase();
  if (!["rtsp", "rtsps", "http", "https"].includes(scheme)) {
    throw new HttpError(
      400,
      `Stream URL must start with rtsp:// (got ${JSON.stringify(s.slice(0, 24))}). Use the IP/username/password fields instead of typing a URL by hand.`,
    );
  }
  if (/\s/.test(s)) throw new HttpError(400, "Stream URL cannot contain spaces.");
  let authority = m[2];
  if (authority.includes("@")) authority = authority.slice(authority.lastIndexOf("@") + 1);
  let hostname = authority;
  let port: number | null = null;
  if (hostname.startsWith("[")) {
    const end = hostname.indexOf("]");
    if (end < 0) throw new HttpError(400, "Stream URL is missing a camera IP address or hostname.");
    hostname = hostname.slice(1, end);
    const rest = authority.slice(authority.indexOf("]") + 1);
    if (rest.startsWith(":")) {
      if (!/^\d+$/.test(rest.slice(1))) throw new HttpError(400, "Invalid port in stream URL.");
      port = Number(rest.slice(1));
    }
  } else {
    const idx = hostname.lastIndexOf(":");
    if (idx >= 0) {
      const p = hostname.slice(idx + 1);
      hostname = hostname.slice(0, idx);
      if (p !== "") {
        if (!/^\d+$/.test(p)) throw new HttpError(400, "Invalid port in stream URL.");
        port = Number(p);
      }
    }
  }
  if (!hostname) throw new HttpError(400, "Stream URL is missing a camera IP address or hostname.");
  if (port != null && (port < 1 || port > 65535)) throw new HttpError(400, `Invalid port ${port} in stream URL.`);
  return s;
}

function parseRoi(raw: string | null | undefined): number[][] {
  try {
    const roi = JSON.parse(raw || "[]");
    return Array.isArray(roi) && roi.length >= 3 ? roi : [];
  } catch {
    return [];
  }
}

function storeRoi(roi: unknown): string {
  if (!roi || !Array.isArray(roi)) return "";
  try {
    const pts = roi.map((p) => [Number((p as number[])[0]), Number((p as number[])[1])]);
    if (pts.length < 3 || pts.some((p) => !Number.isFinite(p[0]) || !Number.isFinite(p[1]))) return "";
    return JSON.stringify(pts);
  } catch {
    return "";
  }
}

function deriveMode(face: boolean, fire: boolean): string {
  if (fire) return "fire";
  if (face) return "face";
  return "off";
}

async function zonePair(
  zoneId: unknown,
  zoneName: unknown,
  idWasSet: boolean,
): Promise<{ zone_id: number | null; zone_name: string }> {
  if (idWasSet) {
    if (!zoneId) return { zone_id: null, zone_name: "" };
    const row = await prisma.zones.findUnique({ where: { id: BigInt(Number(zoneId)) } });
    if (!row) throw new HttpError(400, "Unknown zone");
    return { zone_id: Number(row.id), zone_name: row.name };
  }
  const name = String(zoneName || "").trim();
  if (!name) return { zone_id: null, zone_name: "" };
  const row = await prisma.zones.findFirst({ where: { name: { equals: name, mode: "insensitive" } } });
  if (row) return { zone_id: Number(row.id), zone_name: row.name };
  return { zone_id: null, zone_name: name };
}

type Cam = {
  id: bigint;
  name: string;
  location: string;
  gate_label: string;
  device_id: string;
  zone_name: string;
  status: string;
  last_seen: string;
  created_at: string;
  rtsp_url: string | null;
  detection_mode: string;
  face_enabled: number;
  fire_enabled: number;
  vehicle_enabled: number;
  lifter_enabled: number;
  detection_roi: string;
  relay_id: number | null;
  auth_mode: string;
  access_point_id: number | null;
  active: number;
  zone_id: number | null;
};

function cameraForClient(row: Cam, zoneLive: string | null, status?: string) {
  const out: Record<string, unknown> = {
    ...row,
    id: Number(row.id),
    detection_roi: parseRoi(row.detection_roi),
    auth_mode: row.auth_mode || "camera_relay",
    rtsp_url: redactRtspPassword(row.rtsp_url),
  };
  if (row.zone_id && zoneLive) out.zone_name = zoneLive;
  if (status) out.status = status;
  return out;
}

async function zoneNames(): Promise<Map<number, string>> {
  const zones = await prisma.zones.findMany({ select: { id: true, name: true } });
  return new Map(zones.map((z) => [Number(z.id), z.name]));
}

export async function listCameras() {
  const [rows, names, live] = await Promise.all([
    prisma.cameras.findMany({ orderBy: { id: "asc" } }),
    zoneNames(),
    liveDevices(),
  ]);
  const cameras = rows.map((row) => {
    const dev = row.device_id || `CAM-${Number(row.id)}`;
    const status = live && live[dev] ? "online" : "offline";
    return cameraForClient(row, row.zone_id ? names.get(row.zone_id) || null : null, status);
  });
  return jsonSafe({ cameras });
}

async function liveDevices(): Promise<Record<string, boolean> | null> {
  try {
    const res = await visionFetch("/internal/cameras/live");
    if (!res.ok) return null;
    const data = (await res.json()) as { live?: Record<string, boolean> };
    return data.live || {};
  } catch {
    return null;
  }
}

async function renumber(tx: Tx) {
  const rows = await tx.cameras.findMany({ orderBy: { id: "asc" }, select: { id: true, device_id: true } });
  let seq = 0;
  for (const row of rows) {
    const did = (row.device_id || "").trim();
    if (did && !AUTO_DEVICE.test(did.toUpperCase())) continue;
    seq += 1;
    const next = `CAM-${String(seq).padStart(2, "0")}`;
    if (did !== next) {
      await tx.cameras.update({ where: { id: row.id }, data: { device_id: next } });
    }
  }
}

function flagBool(v: unknown, fallback: boolean): boolean {
  if (v == null) return fallback;
  return Boolean(v);
}

export async function createCamera(body: Record<string, unknown>) {
  const detectionMode = String(body.detection_mode ?? "face");
  if (!DETECTION_MODES.includes(detectionMode as (typeof DETECTION_MODES)[number])) {
    throw new HttpError(400, `Invalid detection_mode '${detectionMode}'; expected one of ('face', 'fire', 'off').`);
  }
  const faceGiven = body.face_enabled != null;
  const fireGiven = body.fire_enabled != null;
  let face: boolean;
  let fire: boolean;
  if (faceGiven || fireGiven) {
    face = flagBool(body.face_enabled, false);
    fire = flagBool(body.fire_enabled, false);
    if (face && fire) throw new HttpError(400, FACE_FIRE_MSG);
  } else {
    face = detectionMode === "face";
    fire = detectionMode === "fire";
  }
  const zone = await zonePair(body.zone_id, body.zone_name, body.zone_id != null);
  const name = String(body.name ?? "").trim();
  const deviceId = String(body.device_id ?? "").trim();
  const now = utcNow();
  const auth = String(body.auth_mode || "camera_relay");
  const row = await prisma.$transaction(async (tx) => {
    const created = await tx.cameras.create({
      data: {
        name: name || "pending",
        location: String(body.location ?? ""),
        gate_label: String(body.gate_label ?? "Main Entrance"),
        device_id: deviceId,
        zone_name: zone.zone_name,
        zone_id: zone.zone_id,
        rtsp_url: normalizeRtspUrl(body.rtsp_url as string | null | undefined),
        detection_mode: deriveMode(face, fire),
        face_enabled: face ? 1 : 0,
        fire_enabled: fire ? 1 : 0,
        vehicle_enabled: body.vehicle_enabled ? 1 : 0,
        lifter_enabled: body.lifter_enabled ? 1 : 0,
        detection_roi: storeRoi(body.detection_roi),
        relay_id: body.relay_id ? Number(body.relay_id) : null,
        active: body.active === false || body.active === 0 ? 0 : 1,
        auth_mode: auth || "camera_relay",
        access_point_id: body.access_point_id ? Number(body.access_point_id) : null,
        status: "online",
        last_seen: now,
        created_at: now,
      },
    });
    if (!name) {
      await tx.cameras.update({ where: { id: created.id }, data: { name: `Camera ${Number(created.id)}` } });
    }
    if (!deviceId) await renumber(tx);
    return tx.cameras.findUniqueOrThrow({ where: { id: created.id } });
  });
  const names = await zoneNames();
  return jsonSafe(cameraForClient(row, row.zone_id ? names.get(row.zone_id) || null : null));
}

export async function updateCamera(cameraId: number, body: Record<string, unknown>) {
  const existing = await prisma.cameras.findUnique({ where: { id: BigInt(cameraId) } });
  if (!existing) throw new HttpError(404, "Camera not found");
  const data: Prisma.camerasUpdateInput = {};
  const textKeys = ["name", "location", "gate_label", "device_id", "status"] as const;
  for (const key of textKeys) {
    if (key in body && body[key] != null) data[key] = String(body[key]);
  }
  if ("zone_id" in body || "zone_name" in body) {
    const zone = await zonePair(body.zone_id, body.zone_name, "zone_id" in body);
    data.zone_id = zone.zone_id;
    data.zone_name = zone.zone_name;
  }
  if ("rtsp_url" in body) {
    const merged = keepStoredRtspPassword(
      body.rtsp_url == null ? null : String(body.rtsp_url),
      existing.rtsp_url,
    );
    data.rtsp_url = normalizeRtspUrl(merged);
  }
  if ("detection_roi" in body) data.detection_roi = storeRoi(body.detection_roi);
  if ("relay_id" in body) data.relay_id = body.relay_id ? Number(body.relay_id) : null;
  if ("access_point_id" in body) data.access_point_id = body.access_point_id ? Number(body.access_point_id) : null;
  if ("auth_mode" in body && body.auth_mode != null) {
    const mode = String(body.auth_mode || "camera_relay").trim().toLowerCase();
    data.auth_mode = AUTH_MODES.has(mode) ? mode : "camera_relay";
  }
  let touches = ("face_enabled" in body && body.face_enabled != null) || ("fire_enabled" in body && body.fire_enabled != null);
  if ("detection_mode" in body && body.detection_mode != null && !touches) {
    const dm = String(body.detection_mode);
    if (!DETECTION_MODES.includes(dm as (typeof DETECTION_MODES)[number])) {
      throw new HttpError(400, `Invalid detection_mode '${dm}'; expected one of ('face', 'fire', 'off').`);
    }
    data.face_enabled = dm === "face" ? 1 : 0;
    data.fire_enabled = dm === "fire" ? 1 : 0;
    touches = true;
  }
  if ("face_enabled" in body && body.face_enabled != null) data.face_enabled = body.face_enabled ? 1 : 0;
  if ("fire_enabled" in body && body.fire_enabled != null) data.fire_enabled = body.fire_enabled ? 1 : 0;
  if (touches) {
    const newFace = data.face_enabled != null ? Boolean(data.face_enabled) : Boolean(existing.face_enabled);
    const newFire = data.fire_enabled != null ? Boolean(data.fire_enabled) : Boolean(existing.fire_enabled);
    if (newFace && newFire) throw new HttpError(400, FACE_FIRE_MSG);
    data.face_enabled = newFace ? 1 : 0;
    data.fire_enabled = newFire ? 1 : 0;
    data.detection_mode = deriveMode(newFace, newFire);
  }
  if ("vehicle_enabled" in body && body.vehicle_enabled != null) data.vehicle_enabled = body.vehicle_enabled ? 1 : 0;
  if ("lifter_enabled" in body && body.lifter_enabled != null) data.lifter_enabled = body.lifter_enabled ? 1 : 0;
  if ("active" in body && body.active != null) data.active = body.active ? 1 : 0;
  if (!Object.keys(data).length) throw new HttpError(404, "Camera not found");
  const row = await prisma.cameras.update({ where: { id: existing.id }, data });
  const names = await zoneNames();
  return jsonSafe(cameraForClient(row, row.zone_id ? names.get(row.zone_id) || null : null));
}

export async function deleteCamera(cameraId: number) {
  const cams = await prisma.cameras.findMany({ select: { id: true } });
  if (!cams.some((c) => Number(c.id) === cameraId)) throw new HttpError(404, "Camera not found");
  if (cams.length <= 1) throw new HttpError(400, "Cannot delete the last camera — add a replacement first.");
  await prisma.$transaction(async (tx) => {
    await tx.shutters.deleteMany({ where: { camera_id: cameraId } });
    await tx.cameras.delete({ where: { id: BigInt(cameraId) } });
    await renumber(tx);
  });
  return { success: true };
}

export async function setCameraShuttersEnabled(cameraId: number, enabled: boolean) {
  const cam = await prisma.cameras.findUnique({ where: { id: BigInt(cameraId) }, select: { id: true } });
  if (!cam) throw new HttpError(404, "Camera not found");
  const res = await prisma.shutters.updateMany({
    where: { camera_id: cameraId },
    data: { enabled: enabled ? 1 : 0, updated_at: utcNow() },
  });
  return { success: true, touched: res.count };
}

function relayOut(row: {
  id: bigint;
  enabled: number;
  last_test_ok: number | null;
  [key: string]: unknown;
}) {
  return jsonSafe({
    ...row,
    id: Number(row.id),
    enabled: Boolean(row.enabled),
    last_test_ok: row.last_test_ok == null ? null : Boolean(row.last_test_ok),
    unlocked: false,
  });
}

export async function listRelays() {
  const rows = await prisma.relays.findMany({ orderBy: { id: "asc" } });
  return { relays: rows.map((r) => relayOut(r)) };
}

export async function getRelay(relayId: number) {
  const row = await prisma.relays.findUnique({ where: { id: BigInt(relayId) } });
  if (!row) throw new HttpError(404, "Relay not found");
  return relayOut(row);
}

export async function createRelay(body: Record<string, unknown>) {
  const backend = String(body.backend ?? "hw584").trim().toLowerCase();
  if (backend !== "hw584") throw new HttpError(400, "backend must be 'hw584'");
  const now = utcNow();
  const channel = Math.max(1, Math.min(16, Number(body.channel ?? 1) || 1));
  const row = await prisma.relays.create({
    data: {
      name: String(body.name ?? "").trim() || "Relay",
      backend: "hw584",
      host: String(body.host ?? "").trim(),
      port: Number(body.port ?? 80) || 80,
      path_port: String(body.path_port ?? "30000").trim() || "30000",
      channel,
      hold_secs: Math.max(1, Number(body.hold_secs ?? 5) || 5),
      timeout_secs: Number(body.timeout_secs ?? 1.5) || 1.5,
      enabled: body.enabled === false ? 0 : 1,
      notes: String(body.notes ?? ""),
      created_at: now,
      updated_at: now,
    },
  });
  return relayOut(row);
}

export async function updateRelay(relayId: number, body: Record<string, unknown>) {
  const existing = await prisma.relays.findUnique({ where: { id: BigInt(relayId) } });
  if (!existing) throw new HttpError(404, "Relay not found");
  const data: Prisma.relaysUpdateInput = {};
  if ("name" in body && body.name != null) data.name = String(body.name);
  if ("backend" in body && body.backend != null) {
    if (String(body.backend).trim().toLowerCase() !== "hw584") throw new HttpError(400, "backend must be 'hw584'");
    data.backend = "hw584";
  }
  if ("host" in body && body.host != null) data.host = String(body.host);
  if ("port" in body && body.port != null) data.port = Number(body.port);
  if ("path_port" in body && body.path_port != null) data.path_port = String(body.path_port);
  if ("channel" in body && body.channel != null) data.channel = Math.max(1, Math.min(16, Number(body.channel)));
  if ("hold_secs" in body && body.hold_secs != null) data.hold_secs = Math.max(1, Number(body.hold_secs));
  if ("timeout_secs" in body && body.timeout_secs != null) data.timeout_secs = Number(body.timeout_secs);
  if ("enabled" in body && body.enabled != null) data.enabled = body.enabled ? 1 : 0;
  if ("notes" in body && body.notes != null) data.notes = String(body.notes);
  if (!Object.keys(data).length) return relayOut(existing);
  data.updated_at = utcNow();
  const row = await prisma.relays.update({ where: { id: existing.id }, data });
  return relayOut(row);
}

export async function deleteRelay(relayId: number) {
  const existing = await prisma.relays.findUnique({ where: { id: BigInt(relayId) }, select: { id: true } });
  if (!existing) throw new HttpError(404, "Relay not found");
  await prisma.$transaction([
    prisma.relays.delete({ where: { id: existing.id } }),
    prisma.cameras.updateMany({ where: { relay_id: relayId }, data: { relay_id: null } }),
  ]);
  return { success: true };
}

const OPEN_ALERT = "shutter_open_alert_secs";
const UNCLEAR_ALERT = "shutter_unclear_alert_secs";

async function intSetting(key: string, fallback: number): Promise<number> {
  const row = await prisma.system_settings.findUnique({ where: { key } });
  const raw = (row?.value || "").trim();
  if (!raw) return fallback;
  const n = Number(raw);
  return Number.isFinite(n) ? Math.max(0, Math.trunc(n)) : fallback;
}

export async function shutterSettings() {
  const openDefault = Number(process.env.VISION_SHUTTER_OPEN_ALERT_SECS || 300);
  const unclearDefault = Number(process.env.VISION_SHUTTER_UNCLEAR_ALERT_SECS || 600);
  return {
    open_alert_secs: await intSetting(OPEN_ALERT, openDefault),
    unclear_alert_secs: await intSetting(UNCLEAR_ALERT, unclearDefault),
  };
}

export async function saveShutterSettings(body: Record<string, unknown>) {
  const now = utcNow();
  if (body.open_alert_secs != null) {
    await prisma.system_settings.upsert({
      where: { key: OPEN_ALERT },
      create: { key: OPEN_ALERT, value: String(Math.max(10, Number(body.open_alert_secs))), updated_at: now },
      update: { value: String(Math.max(10, Number(body.open_alert_secs))), updated_at: now },
    });
  }
  if (body.unclear_alert_secs != null) {
    await prisma.system_settings.upsert({
      where: { key: UNCLEAR_ALERT },
      create: { key: UNCLEAR_ALERT, value: String(Math.max(30, Number(body.unclear_alert_secs))), updated_at: now },
      update: { value: String(Math.max(30, Number(body.unclear_alert_secs))), updated_at: now },
    });
  }
  return shutterSettings();
}

function refsRoot(): string {
  const fromFrontend = path.resolve(process.cwd(), "..", "backend", "shutter_refs");
  const fromRoot = path.resolve(process.cwd(), "backend", "shutter_refs");
  if (fs.existsSync(path.resolve(process.cwd(), "..", "backend"))) return fromFrontend;
  return fromRoot;
}

function referenceSummary(shutterId: number) {
  const folder = path.join(refsRoot(), String(shutterId));
  const items: { stem: string; label: string }[] = [];
  if (fs.existsSync(folder)) {
    for (const name of fs.readdirSync(folder)) {
      if (!name.endsWith(".jpg")) continue;
      const stem = name.slice(0, -4);
      const label = stem.startsWith("closed_") ? "closed" : stem.startsWith("open_") ? "open" : "";
      if (label) items.push({ stem, label });
    }
  }
  const open = items.filter((i) => i.label === "open").length;
  const closed = items.filter((i) => i.label === "closed").length;
  return { open, closed, calibrated: open > 0 && closed > 0, items };
}

function parseQuad(raw: string): number[][] {
  try {
    const quad = JSON.parse(raw || "[]");
    if (Array.isArray(quad) && quad.length === 4) return quad;
  } catch {
    /* malformed stored quad reads as empty */
  }
  return [];
}

type ShutterRow = {
  id: bigint;
  camera_id: number;
  name: string;
  quad: string;
  enabled: number;
  open_threshold_secs: number;
  state: string;
  state_since: string;
  last_alert_at: string;
  created_at: string;
  updated_at: string;
};

async function shutterPayload(row: ShutterRow, settings: { open_alert_secs: number }) {
  const id = Number(row.id);
  return jsonSafe({
    ...row,
    id,
    quad: parseQuad(row.quad),
    enabled: Boolean(row.enabled),
    effective_threshold_secs: Number(row.open_threshold_secs || 0) || Number(settings.open_alert_secs),
    references: referenceSummary(id),
    live: { observed: null, held_secs: 0.0, unclear_secs: 0.0 },
  });
}

export async function listShutters(cameraId: number | null) {
  const [rows, settings] = await Promise.all([
    prisma.shutters.findMany({
      where: cameraId == null ? undefined : { camera_id: cameraId },
      orderBy: cameraId == null ? [{ camera_id: "asc" }, { id: "asc" }] : { id: "asc" },
    }),
    shutterSettings(),
  ]);
  const shutters = await Promise.all(rows.map((row) => shutterPayload(row, settings)));
  return { shutters, settings };
}

function validateQuad(quad: unknown): number[][] {
  if (quad == null) return [];
  if (!Array.isArray(quad) || quad.length !== 4) throw new HttpError(400, "quad must be exactly 4 [x, y] points.");
  const out: number[][] = [];
  for (const pt of quad) {
    if (!Array.isArray(pt) || pt.length !== 2) throw new HttpError(400, "each quad point must be [x, y].");
    const x = Number(pt[0]);
    const y = Number(pt[1]);
    if (!Number.isFinite(x) || !Number.isFinite(y)) throw new HttpError(400, "quad coordinates must be finite.");
    if (x < 0 || x > 1 || y < 0 || y > 1) {
      throw new HttpError(400, "quad coordinates must be normalized to 0..1 of the frame.");
    }
    out.push([Math.round(x * 1e5) / 1e5, Math.round(y * 1e5) / 1e5]);
  }
  const xs = out.map((p) => p[0]);
  const ys = out.map((p) => p[1]);
  if (Math.max(...xs) - Math.min(...xs) < 0.02 || Math.max(...ys) - Math.min(...ys) < 0.02) {
    throw new HttpError(400, "The region is too small - draw it over the shutter.");
  }
  return out;
}

export async function createShutter(body: Record<string, unknown>) {
  const cameraId = Number(body.camera_id);
  if (!Number.isInteger(cameraId)) throw new HttpError(404, "Camera not found");
  const cam = await prisma.cameras.findUnique({ where: { id: BigInt(cameraId) }, select: { id: true } });
  if (!cam) throw new HttpError(404, "Camera not found");
  const quad = validateQuad(body.quad);
  const now = utcNow();
  const row = await prisma.shutters.create({
    data: {
      camera_id: cameraId,
      name: String(body.name ?? "").trim() || `Shutter ${cameraId}`,
      quad: JSON.stringify(quad),
      enabled: 1,
      open_threshold_secs: Math.max(0, Number(body.open_threshold_secs || 0) || 0),
      state: "unknown",
      state_since: "",
      last_alert_at: "",
      created_at: now,
      updated_at: now,
    },
  });
  return shutterPayload(row, await shutterSettings());
}

export async function updateShutter(shutterId: number, body: Record<string, unknown>) {
  const existing = await prisma.shutters.findUnique({ where: { id: BigInt(shutterId) } });
  if (!existing) throw new HttpError(404, "Shutter not found");
  const data: Prisma.shuttersUpdateInput = {};
  if ("name" in body && body.name != null) data.name = String(body.name).trim();
  if ("enabled" in body && body.enabled != null) data.enabled = body.enabled ? 1 : 0;
  if ("open_threshold_secs" in body && body.open_threshold_secs != null) {
    data.open_threshold_secs = Math.max(0, Number(body.open_threshold_secs) || 0);
  }
  if ("quad" in body && body.quad != null) {
    data.quad = JSON.stringify(validateQuad(body.quad));
    data.state = "unknown";
    data.state_since = "";
    data.last_alert_at = "";
  }
  data.updated_at = utcNow();
  const row = Object.keys(data).length > 1
    ? await prisma.shutters.update({ where: { id: existing.id }, data })
    : existing;
  return shutterPayload(row, await shutterSettings());
}

export async function deleteShutter(shutterId: number) {
  const existing = await prisma.shutters.findUnique({ where: { id: BigInt(shutterId) }, select: { id: true } });
  if (!existing) throw new HttpError(404, "Shutter not found");
  await prisma.shutters.delete({ where: { id: existing.id } });
  const folder = path.join(refsRoot(), String(shutterId));
  if (fs.existsSync(folder)) {
    for (const name of fs.readdirSync(folder)) {
      try {
        fs.unlinkSync(path.join(folder, name));
      } catch {
        /* a locked reference file must not undo the row delete */
      }
    }
    try {
      fs.rmdirSync(folder);
    } catch {
      /* directory not empty */
    }
  }
  return { success: true };
}

export function parseId(raw: string): number | null {
  if (!/^\d+$/.test(raw)) return null;
  return Number(raw);
}
