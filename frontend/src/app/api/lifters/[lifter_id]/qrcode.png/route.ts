import QRCode from "qrcode";
import { NextResponse } from "next/server";
import { guard } from "@/lib/api-guard";
import { getLifter } from "@/lib/fleet-data";
import { pathId } from "@/lib/route-query";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ lifter_id: string }> };

export async function GET(request: Request, ctx: Ctx) {
  const gate = await guard("fleet.view", request);
  if (!isSession(gate)) return gate;
  const id = pathId((await ctx.params).lifter_id);
  const lifter = id == null ? null : await getLifter(id);
  if (!lifter) return NextResponse.json({ detail: "Lifter not found" }, { status: 404 });
  const png = await QRCode.toBuffer(String(lifter.qr_payload || ""), {
    type: "png",
    margin: 2,
    scale: 10,
    errorCorrectionLevel: "M",
  });
  return new Response(new Uint8Array(png), {
    headers: { "Content-Type": "image/png", "Cache-Control": "private, max-age=86400" },
  });
}
