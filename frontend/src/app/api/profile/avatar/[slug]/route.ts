import fs from "node:fs";
import { NextResponse } from "next/server";
import { detail, findAvatar, safeComponent } from "@/lib/office-api";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ slug: string }> };

export async function GET(_request: Request, ctx: Ctx) {
  const slug = (await ctx.params).slug;
  if (!safeComponent(slug)) return detail(400, "Invalid path");
  const file = findAvatar(slug);
  if (!file) return detail(404, "No profile picture.");
  const bytes = fs.readFileSync(file);
  return new NextResponse(bytes, {
    headers: { "content-type": "image/jpeg", "cache-control": "private, max-age=60" },
  });
}
