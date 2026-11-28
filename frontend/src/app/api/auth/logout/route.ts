import { NextResponse } from "next/server";
import { clearAdminCookie } from "@/lib/office-api";

export const runtime = "nodejs";

export async function POST() {
  const res = NextResponse.json({ success: true });
  clearAdminCookie(res);
  return res;
}
