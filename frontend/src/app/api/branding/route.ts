import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { brandingPayload, detail, readJson, setSetting } from "@/lib/office-api";

export const runtime = "nodejs";

export async function GET() {
  return Response.json(await brandingPayload());
}

export async function PUT(request: Request) {
  const gate = await guard("user.manage", request);
  if (!isSession(gate)) return gate;
  const body = await readJson(request);
  if (!body) return detail(422, "Invalid request.");
  if ("name" in body && body.name != null) {
    if (typeof body.name !== "string") return detail(422, "Invalid request.");
    const name = body.name.trim();
    if (!name) return detail(400, "Site name cannot be empty.");
    if (name.length > 60) return detail(400, "Site name is too long (max 60).");
    await setSetting("brand_name", name);
  }
  if ("tagline" in body && body.tagline != null) {
    if (typeof body.tagline !== "string") return detail(422, "Invalid request.");
    const tagline = body.tagline.trim();
    if (tagline.length > 60) return detail(400, "Tagline is too long (max 60).");
    await setSetting("brand_tagline", tagline);
  }
  return Response.json(await brandingPayload());
}
