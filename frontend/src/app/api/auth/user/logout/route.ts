import { NextResponse } from "next/server";
import { clearUserCookie } from "@/lib/office-api";

export const runtime = "nodejs";

export async function POST() {
  const res = NextResponse.json({ success: true });
  clearUserCookie(res);
  return res;
}
