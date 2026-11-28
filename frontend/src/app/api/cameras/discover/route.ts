import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { proxyBrowser } from "@/lib/vision-proxy";

export const runtime = "nodejs";

/** Manager-ranked in permissions.py. camera.view would let the kiosk scan the LAN. */
export async function GET(request: Request) {
  const gate = await guard("camera.edit", request);
  if (!isSession(gate)) return gate;
  return proxyBrowser(request, "/api/cameras/discover");
}
