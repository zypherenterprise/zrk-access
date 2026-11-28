import { guard } from "@/lib/api-guard";
import { proxyPython } from "@/lib/python-proxy";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ clip_id: string }> };

export async function POST(request: Request, _ctx: Ctx) {
  const gate = await guard("activity.edit", request);
  if (!isSession(gate)) return gate;
  return proxyPython(request);
}
