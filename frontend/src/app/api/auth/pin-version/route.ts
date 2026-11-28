import { settingVersion } from "@/lib/office-api";
import { NextResponse } from "next/server";

export const runtime = "nodejs";

export async function GET() {
  return NextResponse.json({ version: await settingVersion("monitor_pin_version") });
}
