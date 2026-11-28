import { NextResponse } from "next/server";
import { jsonSafe, prisma } from "@/lib/prisma";
import {
  detail,
  devicePublic,
  hrmGate,
  loadDevices,
  parseIpv4,
  serialOk,
  utcNow,
} from "@/lib/hrm-api";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const SPEEDFACE_MODEL = "SpeedFace-V5L";

export async function GET(request: Request) {
  const denied = await hrmGate(request);
  if (denied) return denied;
  return NextResponse.json(jsonSafe({ devices: await loadDevices() }));
}

export async function POST(request: Request) {
  const denied = await hrmGate(request);
  if (denied) return denied;
  const body = (await request.json().catch(() => null)) as {
    serial_number?: string;
    zone_id?: number | null;
    lan_ip?: string | null;
    zk_port?: number;
    zk_comm_key?: number;
  } | null;
  if (!body) return detail("Enter a valid IPv4 address for the SpeedFace-V5L.", 400);
  let lanIp = "";
  try {
    lanIp = parseIpv4(body.lan_ip || "");
  } catch {
    if (!(body.lan_ip || "").trim()) {
      return detail("LAN IP is required so this server can reach the SpeedFace-V5L.", 400);
    }
    return detail("Enter a valid IPv4 address for the SpeedFace-V5L.", 400);
  }
  const serial = (body.serial_number || "").trim();
  if (!serial) {
    return detail(
      "Could not read the hardware serial number. Check Comm Key and that this is a ZKTeco reader.",
      400,
    );
  }
  if (!serialOk(serial)) {
    return detail(
      "Serial number looks wrong. The reader should report its hardware SN over TCP 4370.",
      400,
    );
  }
  const port = body.zk_port == null ? 4370 : Number(body.zk_port);
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    return detail("Port must be 1–65535 (SpeedFace-V5L default is 4370)", 400);
  }
  const comm = body.zk_comm_key == null ? 0 : Number(body.zk_comm_key);
  if (!Number.isInteger(comm) || comm < 0 || comm > 999999) {
    return detail("Comm Key must be 0–999999", 400);
  }
  const clashSn = await prisma.hrm_devices.findUnique({ where: { serial_number: serial } });
  if (clashSn) return detail("A device with this serial number is already added", 409);
  const clashIp = await prisma.hrm_devices.findFirst({ where: { lan_ip: lanIp } });
  if (clashIp) {
    return detail(`A device at ${lanIp} is already added (${clashIp.serial_number})`, 409);
  }
  const now = utcNow();
  const zoneId = body.zone_id ? Number(body.zone_id) : null;
  const row = await prisma.hrm_devices.create({
    data: {
      serial_number: serial,
      zone_id: zoneId,
      lan_ip: lanIp,
      zk_port: port,
      zk_comm_key: comm,
      model: SPEEDFACE_MODEL,
      status: "OFFLINE",
      created_at: now,
      updated_at: now,
    },
  });
  const zone = zoneId
    ? await prisma.zones.findUnique({ where: { id: BigInt(zoneId) }, select: { name: true } })
    : null;
  return NextResponse.json(jsonSafe(devicePublic(row, zone?.name ?? null)));
}
