import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { detail, json, listRoles, readJson, saveRole } from "@/lib/office-api";

export const runtime = "nodejs";

export async function GET(request: Request) {
  const gate = await guard("user.manage", request);
  if (!isSession(gate)) return gate;
  return json({ roles: await listRoles() });
}

export async function POST(request: Request) {
  const gate = await guard("user.manage", request);
  if (!isSession(gate)) return gate;
  const body = await readJson(request);
  if (!body || typeof body.name !== "string") return detail(422, "Invalid request.");
  if (!body.name.trim()) return detail(400, "Name is required.");
  const description = typeof body.description === "string" ? body.description : "";
  try {
    const role = await saveRole(body.name, description, body.permissions, null);
    return json({ role });
  } catch {
    return detail(400, "Could not save that role.");
  }
}
