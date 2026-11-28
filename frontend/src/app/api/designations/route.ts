import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { prisma } from "@/lib/prisma";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

export async function GET(request: Request) {
  const gate = await guard("employee.view", request);
  if (!isSession(gate)) return gate;
  const rows = await prisma.employee_designations.findMany({
    where: { designation: { not: "" } },
    distinct: ["designation"],
    select: { designation: true },
  });
  const designations = rows
    .map((row) => row.designation)
    .filter((value) => value !== "")
    .sort((a, b) => a.localeCompare(b, undefined, { sensitivity: "base" }));
  return NextResponse.json({ designations });
}
