import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { detail, json, listNotifications, readUserClaims, recipientKey } from "@/lib/office-api";

export const runtime = "nodejs";

export async function GET(request: Request) {
  const gate = await guard("dashboard.view", request);
  if (!isSession(gate)) return gate;
  if (gate.role === "monitor") return detail(401, "Not authenticated");
  const limitParam = new URL(request.url).searchParams.get("limit");
  if (limitParam != null && !/^\d+$/.test(limitParam)) return detail(422, "Invalid request.");
  const limit = Math.max(1, Math.min(limitParam ? Number(limitParam) : 20, 50));
  const claims = gate.role === "user" ? await readUserClaims() : null;
  return json(await listNotifications(recipientKey(gate, claims?.user_id ?? null), limit));
}
