import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { proxyBrowser } from "@/lib/vision-proxy";

export const runtime = "nodejs";

export async function GET(request: Request) {
  const gate = await guard("dashboard.view", request);
  if (!isSession(gate)) return gate;
  return proxyBrowser(request, "/api/welcome");
}

export async function PUT(request: Request) {
  const gate = await guard("settings.edit", request);
  if (!isSession(gate)) return gate;
  return proxyBrowser(request, "/api/welcome");
}
