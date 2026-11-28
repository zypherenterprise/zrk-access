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
  const existing = await prisma.hrm_shift_windows.findUnique({ where: { id: BigInt(raw) } });
  if (!existing) return detail("not found", 404);
  await prisma.hrm_shift_windows.delete({ where: { id: existing.id } });
  return NextResponse.json({ ok: true });
}
