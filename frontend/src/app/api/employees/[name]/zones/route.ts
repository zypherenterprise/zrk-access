import { NextResponse } from "next/server";
import { guard, utcNow } from "@/lib/api-guard";
import { prisma, jsonSafe } from "@/lib/prisma";
import { intList } from "@/lib/route-query";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ name: string }> };

export async function GET(request: Request, ctx: Ctx) {
  const gate = await guard("employee.view", request);
  if (!isSession(gate)) return gate;
  const name = (await ctx.params).name;
  const zones = await prisma.$queryRaw`
    SELECT z.id, z.name, z.description
    FROM employee_zones ez
    JOIN zones z ON ez.zone_id = z.id
    WHERE ez.employee_name = ${name}
    ORDER BY z.name
  `;
  return NextResponse.json(jsonSafe({ zones }));
}

export async function PUT(request: Request, ctx: Ctx) {
  const gate = await guard("employee.edit", request);
  if (!isSession(gate)) return gate;
  const name = (await ctx.params).name;
  const body = (await request.json().catch(() => null)) as { zone_ids?: unknown } | null;
  const zoneIds = intList(body?.zone_ids);
  if (zoneIds == null) return NextResponse.json({ detail: "zone_ids must be a list of integers" }, { status: 400 });
  const now = utcNow();
  await prisma.$transaction(async (tx) => {
    await tx.employee_zones.deleteMany({ where: { employee_name: name } });
    if (zoneIds.length) {
      await tx.employee_zones.createMany({
        data: zoneIds.map((zoneId) => ({ employee_name: name, zone_id: zoneId, assigned_at: now })),
        skipDuplicates: true,
      });
    }
  });
  return NextResponse.json({ success: true });
}
