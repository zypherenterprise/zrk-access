import { NextResponse } from "next/server";
import { guard, utcNow } from "@/lib/api-guard";
import { prisma } from "@/lib/prisma";
import { listEnrolledNames } from "@/lib/repo-paths";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ name: string }> };

export async function PUT(request: Request, ctx: Ctx) {
  const gate = await guard("employee.edit", request);
  if (!isSession(gate)) return gate;
  const name = (await ctx.params).name;
  if (!listEnrolledNames().includes(name)) {
    return NextResponse.json({ detail: "Person not found." }, { status: 404 });
  }
  const body = (await request.json().catch(() => null)) as { designation?: unknown } | null;
  const designation = String(body?.designation ?? "").trim();
  const now = utcNow();
  await prisma.employee_designations.upsert({
    where: { employee_name: name },
    create: { employee_name: name, designation, updated_at: now },
    update: { designation, updated_at: now },
  });
  return NextResponse.json({ success: true });
}
