import { NextResponse } from "next/server";
import { jsonSafe, prisma } from "@/lib/prisma";
import { detail, devicePublic, hrmGate, parseIpv4, utcNow } from "@/lib/hrm-api";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type Ctx = { params: Promise<{ id: string }> };

function deviceId(raw: string): number | null {
  if (!/^\d+$/.test(raw)) return null;
  return Number(raw);
}

export async function PATCH(request: Request, ctx: Ctx) {
  const denied = await hrmGate(request);
  if (denied) return denied;
  const id = deviceId((await ctx.params).id);
  if (id == null) return detail("Device not found", 404);
  const existing = await prisma.hrm_devices.findUnique({ where: { id: BigInt(id) } });
  if (!existing) return detail("Device not found", 404);
  const body = (await request.json().catch(() => null)) as {
    zone_id?: number | null;
    lan_ip?: string | null;
    zk_port?: number | null;
    zk_comm_key?: number | null;
  } | null;
  const data: {
    zone_id?: number | null;
    lan_ip?: string | null;
    zk_port?: number;
    zk_comm_key?: number;
    updated_at?: string;
  } = {};
  if (body && "lan_ip" in body) {
    const raw = body.lan_ip;
    if (typeof raw === "string" && raw.trim()) {
      try {
        data.lan_ip = parseIpv4(raw);
      } catch {
        return detail("Enter a valid IPv4 address for the SpeedFace-V5L.", 400);
      }
      const clash = await prisma.hrm_devices.findFirst({ where: { lan_ip: data.lan_ip } });
      if (clash && Number(clash.id) !== id) {
        return detail(`A device at ${data.lan_ip} is already added (${clash.serial_number})`, 409);
      }
    } else {
      data.lan_ip = null;
    }
  }
  if (body && "zone_id" in body) {
    data.zone_id = body.zone_id ? Number(body.zone_id) : null;
  }
  if (body && typeof body.zk_port === "number") {
    if (!Number.isInteger(body.zk_port) || body.zk_port < 1 || body.zk_port > 65535) {
      return detail("Port must be 1–65535 (SpeedFace-V5L default is 4370)", 400);
    }
    data.zk_port = body.zk_port;
  }
  if (body && typeof body.zk_comm_key === "number") {
    if (!Number.isInteger(body.zk_comm_key) || body.zk_comm_key < 0 || body.zk_comm_key > 999999) {
      return detail("Comm Key must be 0–999999", 400);
    }
    data.zk_comm_key = body.zk_comm_key;
  }
  let row = existing;
  if (Object.keys(data).length) {
    data.updated_at = utcNow();
    row = await prisma.hrm_devices.update({ where: { id: existing.id }, data });
  }
  const zone = row.zone_id
    ? await prisma.zones.findUnique({ where: { id: BigInt(row.zone_id) }, select: { name: true } })
    : null;
  return NextResponse.json(jsonSafe(devicePublic(row, zone?.name ?? null)));
}

export async function DELETE(request: Request, ctx: Ctx) {
  const denied = await hrmGate(request);
  if (denied) return denied;
  const id = deviceId((await ctx.params).id);
  if (id == null) return detail("Device not found", 404);
  const existing = await prisma.hrm_devices.findUnique({ where: { id: BigInt(id) } });
  if (!existing) return detail("Device not found", 404);
  await prisma.$transaction([
    prisma.hrm_device_commands.deleteMany({ where: { device_id: id } }),
    prisma.access_points.updateMany({ where: { hrm_device_id: id }, data: { hrm_device_id: null } }),
    prisma.hrm_devices.delete({ where: { id: existing.id } }),
  ]);
  return NextResponse.json({ ok: true });
}
