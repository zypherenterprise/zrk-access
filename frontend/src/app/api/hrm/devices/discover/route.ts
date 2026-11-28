import { proxyPython } from "@/lib/hrm-api";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export function GET(request: Request) {
  return proxyPython(request);
}

export function POST(request: Request) {
  return proxyPython(request);
}
