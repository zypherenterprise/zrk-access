import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { proxyBrowser } from "@/lib/vision-proxy";

export const runtime = "nodejs";

export async function GET(request: Request) {
  const gate = await guard("hardware.view", request);
  if (!isSession(gate)) return gate;
  return proxyBrowser(request, "/api/door");
}

export async function POST(request: Request) {
  const gate = await guard("hardware.control", request);
  if (!isSession(gate)) return gate;
  return proxyBrowser(request, "/api/door");
}
