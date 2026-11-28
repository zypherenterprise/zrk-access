import fs from "node:fs";
import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { detail, findLogo, proxyBackend, setSetting } from "@/lib/office-api";

export const runtime = "nodejs";

export async function GET() {
  const file = findLogo();
  if (!file) return detail(404, "No logo set.");
  const media = file.endsWith(".png") ? "image/png" : "image/jpeg";
  return new NextResponse(fs.readFileSync(file), {
    headers: { "content-type": media, "cache-control": "public, max-age=60" },
  });
}

export async function POST(request: Request) {
  const gate = await guard("user.manage", request);
  if (!isSession(gate)) return gate;
  return proxyBackend(request, "/api/branding/logo");
}

export async function DELETE(request: Request) {
  const gate = await guard("user.manage", request);
  if (!isSession(gate)) return gate;
  const file = findLogo();
  if (file) {
    try {
      fs.unlinkSync(file);
    } catch {
      /* ignore */
    }
  }
  await setSetting("brand_logo_ext", "");
  return NextResponse.json({ success: true });
}
