import { proxyBackend } from "@/lib/office-api";

export const runtime = "nodejs";

export async function GET(request: Request) {
  const url = new URL(request.url);
  const s = url.searchParams.get("s");
  const query = s == null ? "" : `?s=${encodeURIComponent(s)}`;
  return proxyBackend(request, `/api/branding/icon${query}`);
}
