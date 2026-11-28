import { NextResponse } from "next/server";
import { prisma } from "@/lib/prisma";
import { detail, hrmGate } from "@/lib/hrm-api";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type Ctx = { params: Promise<{ id: string }> };

export async function DELETE(request: Request, ctx: Ctx) {
  const denied = await hrmGate(request);
  if (denied) return denied;
  const raw = (await ctx.params).id;
  if (!/^\d+$/.test(raw)) return detail("not found", 404);
  const existing = await prisma.hrm_access_schedules.findUnique({ where: { id: BigInt(raw) } });
  if (!existing) return detail("not found", 404);
  if (existing.zone_id == null) return detail("Cannot delete the whole-site access schedule", 400);
  await prisma.hrm_access_schedules.delete({ where: { id: existing.id } });
  return NextResponse.json({ ok: true });
}
