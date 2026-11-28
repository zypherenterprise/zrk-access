import { NextResponse } from "next/server";
import { currentSession } from "@/lib/session";
import { adminEmail, detail } from "@/lib/office-api";

export const runtime = "nodejs";

export async function GET() {
  const session = await currentSession();
  if (!session || session.role !== "admin") return detail(401, "Not authenticated");
  return NextResponse.json({
    authenticated: true,
    role: "admin",
    email: await adminEmail(),
  });
}
