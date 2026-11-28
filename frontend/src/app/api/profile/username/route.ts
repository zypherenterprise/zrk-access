import { detail } from "@/lib/office-api";

export const runtime = "nodejs";

export async function PUT() {
  return detail(410, "Sign-in uses an email address. Update it under Your account.");
}
