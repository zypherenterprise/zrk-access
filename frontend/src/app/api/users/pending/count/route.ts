import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { countPending, json } from "@/lib/office-api";

export const runtime = "nodejs";

export async function GET(request: Request) {
  const gate = await guard("user.manage", request);
  if (!isSession(gate)) return gate;
  return json({ count: await countPending() });
}
