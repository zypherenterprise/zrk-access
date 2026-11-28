import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { PERMISSIONS } from "@/lib/office-api";

export const runtime = "nodejs";

export async function GET(request: Request) {
  const gate = await guard("user.manage", request);
  if (!isSession(gate)) return gate;
  return Response.json({ permissions: PERMISSIONS });
}
