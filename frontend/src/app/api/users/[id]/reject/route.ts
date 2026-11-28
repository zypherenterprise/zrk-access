import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { PRIMARY_LOCKED, actorOf, createAlert, detail, json, rejectUser } from "@/lib/office-api";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ id: string }> };

export async function POST(request: Request, ctx: Ctx) {
  const gate = await guard("user.manage", request);
  if (!isSession(gate)) return gate;
  const raw = (await ctx.params).id;
  if (!/^\d+$/.test(raw)) return detail(404, "No such user.");
  const actor = await actorOf(gate);
  let updated: Awaited<ReturnType<typeof rejectUser>>;
  try {
    updated = await rejectUser(Number(raw), actor);
  } catch (err) {
    if (err instanceof Error && err.message === PRIMARY_LOCKED) return detail(400, err.message);
    throw err;
  }
  if (!updated) return detail(404, "No such user.");
  await createAlert("user_access", "medium", `${actor} rejected the access request from ${updated.email}.`);
  return json({ success: true, user: updated });
}
