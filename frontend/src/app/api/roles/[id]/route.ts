import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { detail, getRole, json, readJson, removeRole, saveRole } from "@/lib/office-api";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ id: string }> };

function roleId(raw: string): number | null {
  if (!/^\d+$/.test(raw)) return null;
  return Number(raw);
}

export async function PATCH(request: Request, ctx: Ctx) {
  const gate = await guard("user.manage", request);
  if (!isSession(gate)) return gate;
  const id = roleId((await ctx.params).id);
  if (id === 0) return detail(400, "The Administrator role cannot be changed.");
  if (id == null || !(await getRole(id))) return detail(404, "No such role.");
  const body = await readJson(request);
  if (!body || typeof body.name !== "string") return detail(422, "Invalid request.");
  if (!body.name.trim()) return detail(400, "Name is required.");
  const description = typeof body.description === "string" ? body.description : "";
  const role = await saveRole(body.name, description, body.permissions, id);
  return json({ role });
}

export async function DELETE(request: Request, ctx: Ctx) {
  const gate = await guard("user.manage", request);
  if (!isSession(gate)) return gate;
  const id = roleId((await ctx.params).id);
  if (id === 0) return detail(400, "The Administrator role cannot be deleted.");
  if (id == null || !(await getRole(id))) return detail(404, "No such role.");
  await removeRole(id);
  return Response.json({ success: true });
}
