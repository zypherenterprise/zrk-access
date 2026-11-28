import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { detail, json, listNotifications, markNotificationsRead, readJson, readUserClaims, recipientKey } from "@/lib/office-api";

export const runtime = "nodejs";

export async function POST(request: Request) {
  const gate = await guard("dashboard.view", request);
  if (!isSession(gate)) return gate;
  if (gate.role === "monitor") return detail(401, "Not authenticated");
  const body = await readJson(request);
  if (!body) return detail(422, "Invalid request.");
  let ids: number[] | null = null;
  if (body && Object.prototype.hasOwnProperty.call(body, "ids") && body.ids != null) {
    if (!Array.isArray(body.ids) || body.ids.some((id) => typeof id !== "number" || !Number.isInteger(id))) {
      return detail(422, "Invalid request.");
    }
    ids = body.ids;
  }
  const claims = gate.role === "user" ? await readUserClaims() : null;
  const key = recipientKey(gate, claims?.user_id ?? null);
  await markNotificationsRead(key, ids);
  return json(await listNotifications(key, 20));
}
