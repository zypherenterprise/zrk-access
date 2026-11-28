import { NextResponse } from "next/server";
import { signupEnabled } from "@/lib/office-api";

export const runtime = "nodejs";

export async function GET() {
  return NextResponse.json({ enabled: signupEnabled() });
}
