import { Prisma } from "@prisma/client";
import { NextResponse } from "next/server";
import { guard, utcNow } from "@/lib/api-guard";
import { prisma } from "@/lib/prisma";
import { moveAugmentDir, moveIdentityFiles, sanitizeName, undoIdentityMove } from "@/lib/repo-paths";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ name: string }> };

export async function PUT(request: Request, ctx: Ctx) {
  const gate = await guard("employee.edit", request);
  if (!isSession(gate)) return gate;
  const oldLabel = ((await ctx.params).name || "").trim();
  const body = (await request.json().catch(() => null)) as { new_name?: unknown } | null;
  const newLabel = String(body?.new_name ?? "").trim();
  if (!newLabel) return NextResponse.json({ detail: "New name cannot be empty." }, { status: 400 });

  const oldSafe = sanitizeName(oldLabel);
  const newSafe = sanitizeName(newLabel);
  const moved = moveIdentityFiles(oldSafe, newSafe, oldLabel, newLabel);
  if (!moved.ok) return NextResponse.json({ detail: moved.detail }, { status: moved.status });

  if (moved.message === "same") {
    return NextResponse.json({ success: true, message: `'${newLabel}' saved.`, name: newSafe });
  }

  try {
    const now = utcNow();
    await prisma.$transaction([
      prisma.employee_zones.updateMany({ where: { employee_name: oldSafe }, data: { employee_name: newSafe } }),
      prisma.employee_designations.updateMany({ where: { employee_name: oldSafe }, data: { employee_name: newSafe } }),
      prisma.access_logs.updateMany({
        where: { employee_key: oldSafe },
        data: { name: newSafe, employee_key: newSafe },
      }),
      prisma.hrm_employees.updateMany({
        where: { safe_name: oldSafe },
        data: { safe_name: newSafe, updated_at: now },
      }),
    ]);
  } catch (err) {
    undoIdentityMove(oldSafe, newSafe);
    if (err instanceof Prisma.PrismaClientKnownRequestError && err.code === "P2002") {
      return NextResponse.json({ detail: `'${newLabel}' already exists — choose a different name.` }, { status: 409 });
    }
    const detail = err instanceof Error ? err.message : "Rename failed.";
    return NextResponse.json({ detail }, { status: 500 });
  }

  try {
    moveAugmentDir(oldSafe, newSafe);
  } catch (err) {
    const detail = err instanceof Error ? err.message : "Rename failed.";
    return NextResponse.json({ detail }, { status: 500 });
  }

  return NextResponse.json({
    success: true,
    message: `'${oldLabel}' renamed to '${newLabel}'.`,
    name: newSafe,
  });
}
