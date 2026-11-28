import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { PRIMARY_LOCKED, actorOf, approveUser, createAlert, detail, json, readJson } from "@/lib/office-api";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ id: string }> };

export async function POST(request: Request, ctx: Ctx) {
  const gate = await guard("user.manage", request);
  if (!isSession(gate)) return gate;
  const raw = (await ctx.params).id;
  if (!/^\d+$/.test(raw)) return detail(404, "No such user.");
  const body = await readJson(request);
  if (!body) return detail(422, "Invalid request.");
  let roleId: number | null = null;
  if (Object.prototype.hasOwnProperty.call(body, "role_id") && body.role_id != null) {
    if (typeof body.role_id !== "number" || !Number.isInteger(body.role_id)) return detail(422, "Invalid request.");
    roleId = body.role_id;
  }
  const actor = await actorOf(gate);
  try {
    const updated = await approveUser(Number(raw), roleId, actor);
    if (!updated) return detail(404, "No such user.");
    await createAlert("user_access", "medium", `${actor} approved ${updated.email}.`);
    return json({ success: true, user: updated });
  } catch (err) {
    if (err instanceof Error && (err.message === "Unknown role." || err.message === PRIMARY_LOCKED)) {
      return detail(400, err.message);
    }
    throw err;
  }
}
