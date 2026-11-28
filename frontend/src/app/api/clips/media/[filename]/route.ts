import { guard } from "@/lib/api-guard";
import { proxyPython } from "@/lib/python-proxy";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ filename: string }> };

export async function GET(request: Request, _ctx: Ctx) {
  const gate = await guard("activity.view", request);
  if (!isSession(gate)) return gate;
  return proxyPython(request);
}
