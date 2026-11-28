import { NextResponse } from "next/server";
import { clearMonitorCookie } from "@/lib/office-api";

export const runtime = "nodejs";

export async function POST() {
  const res = NextResponse.json({ success: true });
  clearMonitorCookie(res);
  return res;
}
