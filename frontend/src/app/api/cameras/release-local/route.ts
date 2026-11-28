import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { proxyBrowser } from "@/lib/vision-proxy";

export const runtime = "nodejs";

export async function POST(request: Request) {
  const gate = await guard("employee.edit", request);
  if (!isSession(gate)) return gate;
  return proxyBrowser(request, "/api/cameras/release-local");
}
