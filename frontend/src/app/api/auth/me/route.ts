import { NextResponse } from "next/server";
import { prisma } from "@/lib/prisma";
import { currentSession } from "@/lib/session";
import {
  adminEmail,
  allPermissionIds,
  detail,
  ensureCsrf,
  getSetting,
  isPrimaryUser,
  monitorPermissionIds,
  readUserClaims,
} from "@/lib/office-api";

export const runtime = "nodejs";

export async function GET() {
  const session = await currentSession();
  if (!session) return detail(401, "Not authenticated");

  const role = session.role;
  let bundle = "";
  let permissions: string[] = [];
  let roleName = "";
  let name = "";
  let email = "";
  let avatar = "";
  let primary = false;

  if (role === "admin") {
    bundle = "admin";
    permissions = allPermissionIds();
    roleName = "Administrator";
    const first = await prisma.users.findFirst({
      orderBy: { id: "asc" },
      select: { name: true, email: true },
    });
    email = first?.email || await adminEmail();
    name = first?.name || (await getSetting("admin_display_name")) || email || "Administrator";
    avatar = (await getSetting("admin_avatar_ext")) ? "admin" : "";
    primary = true;
  } else if (role === "user") {
    const claims = await readUserClaims();
    if (!claims) return detail(401, "Not authenticated");
    const state = await prisma.users.findUnique({
      where: { id: BigInt(claims.user_id) },
      select: { name: true, email: true, bundle: true, avatar_ext: true, role_id: true },
    });
    bundle = state?.bundle || "viewer";
    permissions = [...session.permissions].sort();
    email = state?.email || "";
    name = state?.name || email;
    avatar = state?.avatar_ext ? `u${claims.user_id}` : "";
    primary = await isPrimaryUser(claims.user_id);
    if (state?.role_id) {
      const roleRow = await prisma.roles.findUnique({ where: { id: BigInt(state.role_id) } });
      roleName = roleRow?.name || "";
    }
  } else {
    bundle = "viewer";
    permissions = monitorPermissionIds();
  }

  const res = NextResponse.json({
    authenticated: true,
    role,
    bundle,
    permissions,
    role_name: roleName,
    name,
    email,
    username: "",
    avatar_url: avatar ? `/api/profile/avatar/${avatar}` : "",
    primary,
  });
  await ensureCsrf(res);
  return res;
}
