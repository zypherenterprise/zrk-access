import { NextResponse } from "next/server";
import { csrfOk } from "@/lib/api-guard";
import { prisma } from "@/lib/prisma";
import { currentSession, isSession } from "@/lib/session";
import {
  adminEmail,
  detail,
  findAvatar,
  getSetting,
  readJson,
  readUserClaims,
  PRIMARY_LOCKED,
  isPrimaryUser,
  setUserName,
} from "@/lib/office-api";

export const runtime = "nodejs";

async function consoleSession() {
  const session = await currentSession();
  if (!session) return detail(403, "Not a dashboard session.");
  if (session.role === "monitor") return detail(401, "Not authenticated");
  if (session.role !== "admin" && session.role !== "user") return detail(403, "Not a dashboard session.");
  return session;
}

export async function GET() {
  const session = await consoleSession();
  if (!isSession(session)) return session;
  if (session.role === "admin") {
    const email = await adminEmail();
    const slug = "admin";
    return NextResponse.json({
      slug,
      role: "admin",
      name: (await getSetting("admin_display_name")) || email || "Administrator",
      email,
      username: "",
      bundle: "admin",
      avatar_url: findAvatar(slug) ? `/api/profile/avatar/${slug}` : "",
    });
  }
  const claims = await readUserClaims();
  if (!claims) return detail(403, "Not a dashboard session.");
  const row = await prisma.users.findUnique({
    where: { id: BigInt(claims.user_id) },
    select: { name: true, email: true, bundle: true },
  });
  const slug = `u${claims.user_id}`;
  return NextResponse.json({
    slug,
    role: "user",
    name: row?.name || "",
    email: row?.email || "",
    username: "",
    bundle: row?.bundle || "viewer",
    avatar_url: findAvatar(slug) ? `/api/profile/avatar/${slug}` : "",
  });
}

export async function PUT(request: Request) {
  const session = await consoleSession();
  if (!isSession(session)) return session;
  if (!(await csrfOk(request))) return detail(403, "CSRF check failed");
  const body = await readJson(request);
  if (!body || typeof body.name !== "string") return detail(422, "Invalid request.");
  const name = body.name.trim();
  if (!name) return detail(400, "Display name cannot be empty.");
  if (name.length > 80) return detail(400, "Display name is too long.");
  if (session.role === "admin") return detail(400, PRIMARY_LOCKED);
  const claims = await readUserClaims();
  if (!claims) return detail(403, "Not a dashboard session.");
  if (await isPrimaryUser(claims.user_id)) return detail(400, PRIMARY_LOCKED);
  try {
    await setUserName(claims.user_id, name);
  } catch (err) {
    if (err instanceof Error && err.message === PRIMARY_LOCKED) return detail(400, err.message);
    throw err;
  }
  return NextResponse.json({ success: true, name });
}
