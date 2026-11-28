import { guard } from "@/lib/api-guard";
import { proxyPython } from "@/lib/python-proxy";
import { isSession } from "@/lib/session";

export const runtime = "nodejs";

function permission(method: string): string {
  const verb = method.toUpperCase();
  if (verb === "GET" || verb === "HEAD") return "settings.view";
  if (verb === "DELETE") return "user.manage";
  return "settings.edit";
}

async function handle(request: Request) {
  const gate = await guard(permission(request.method), request);
  if (!isSession(gate)) return gate;
  return proxyPython(request);
}

export const GET = handle;
export const POST = handle;
export const PUT = handle;
export const PATCH = handle;
export const DELETE = handle;
