import fs from "node:fs";
import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import {
  USER_STATUSES,
  actorOf,
  createAlert,
  deleteUser,
  detail,
  findAvatar,
  json,
  readJson,
  PRIMARY_LOCKED,
  setUserName,
  setUserRole,
  setUserStatus,
} from "@/lib/office-api";

export const runtime = "nodejs";

type Ctx = { params: Promise<{ id: string }> };

function userId(raw: string): number | null {
  if (!/^\d+$/.test(raw)) return null;
  return Number(raw);
}

export async function PATCH(request: Request, ctx: Ctx) {
  const gate = await guard("user.manage", request);
  if (!isSession(gate)) return gate;
  const id = userId((await ctx.params).id);
  if (id == null) return detail(404, "No such user.");
  if (id === 0) return detail(400, "The administrator is changed from Profile.");
  const body = await readJson(request);
  if (!body) return detail(422, "Invalid request.");
  const actor = await actorOf(gate);
  let updated: Awaited<ReturnType<typeof setUserName>> = null;

  if (Object.prototype.hasOwnProperty.call(body, "role_id")) {
    const raw = body.role_id;
    if (raw != null && (typeof raw !== "number" || !Number.isInteger(raw))) return detail(422, "Invalid request.");
    try {
      updated = await setUserRole(id, raw == null ? null : raw, actor);
    } catch (err) {
      if (err instanceof Error && (err.message === "Unknown role." || err.message === PRIMARY_LOCKED)) {
        return detail(400, err.message);
      }
      throw err;
    }
    if (!updated) return detail(404, "No such user.");
    await createAlert("user_access", "medium", `${actor} changed the role for ${updated.email}.`);
  }

  if (body.status != null) {
    if (typeof body.status !== "string" || !USER_STATUSES.includes(body.status as (typeof USER_STATUSES)[number])) {
      return detail(400, "Invalid status.");
    }
    try {
      updated = await setUserStatus(id, body.status, actor);
    } catch (err) {
      if (err instanceof Error && (err.message === "Invalid status." || err.message === PRIMARY_LOCKED)) {
        return detail(400, err.message);
      }
      throw err;
    }
    if (!updated) return detail(404, "No such user.");
    await createAlert("user_access", "medium", `${actor} set ${updated.email} to ${body.status}.`);
  }

  if (body.name != null) {
    if (typeof body.name !== "string") return detail(422, "Invalid request.");
    try {
      updated = await setUserName(id, body.name);
    } catch (err) {
      if (err instanceof Error && err.message === PRIMARY_LOCKED) return detail(400, err.message);
      throw err;
    }
    if (!updated) return detail(404, "No such user.");
  }

  if (!updated) return detail(400, "Nothing to update.");
  return json({ success: true, user: updated });
}

export async function DELETE(request: Request, ctx: Ctx) {
  const gate = await guard("user.manage", request);
  if (!isSession(gate)) return gate;
  const id = userId((await ctx.params).id);
  if (id == null) return detail(404, "No such user.");
  if (id === 0) return detail(400, "The administrator cannot be deleted.");
  let removed: Awaited<ReturnType<typeof deleteUser>>;
  try {
    removed = await deleteUser(id);
  } catch (err) {
    if (err instanceof Error && err.message === PRIMARY_LOCKED) return detail(400, err.message);
    throw err;
  }
  if (!removed) return detail(404, "No such user.");
  const avatar = findAvatar(`u${id}`);
  if (avatar) {
    try {
      fs.unlinkSync(avatar);
    } catch {
      /* ignore */
    }
  }
  const actor = await actorOf(gate);
  await createAlert("user_access", "medium", `${actor} deleted the account ${removed.email}.`);
  return Response.json({ success: true });
}
