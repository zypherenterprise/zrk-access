import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import {
  MIN_PASSWORD_LEN,
  actorOf,
  createAlert,
  createApproved,
  detail,
  json,
  listUsers,
  normalizeEmail,
  readJson,
  validEmail,
} from "@/lib/office-api";

export const runtime = "nodejs";

function roleFromBody(body: Record<string, unknown>): number | null | undefined {
  if (!Object.prototype.hasOwnProperty.call(body, "role_id") || body.role_id == null) return null;
  if (typeof body.role_id !== "number" || !Number.isInteger(body.role_id)) return undefined;
  return body.role_id;
}

export async function GET(request: Request) {
  const gate = await guard("user.manage", request);
  if (!isSession(gate)) return gate;
  const status = new URL(request.url).searchParams.get("status") || "";
  return json({ users: await listUsers(status) });
}

export async function POST(request: Request) {
  const gate = await guard("user.manage", request);
  if (!isSession(gate)) return gate;
  const body = await readJson(request);
  if (!body || typeof body.name !== "string" || typeof body.email !== "string" || typeof body.password !== "string") {
    return detail(422, "Invalid request.");
  }
  const email = normalizeEmail(body.email);
  if (!body.name.trim()) return detail(400, "Name is required.");
  if (!validEmail(email)) return detail(400, "Enter a valid email address.");
  if (body.password.length < MIN_PASSWORD_LEN) {
    return detail(400, `Password must be at least ${MIN_PASSWORD_LEN} characters.`);
  }
  const roleId = roleFromBody(body);
  if (roleId === undefined) return detail(422, "Invalid request.");
  const actor = await actorOf(gate);
  try {
    const created = await createApproved(body.name, email, body.password, roleId, actor);
    if (!created) return detail(409, "That email is already registered.");
    await createAlert("user_access", "medium", `${actor} created account ${email}.`);
    return json({ success: true, user: created });
  } catch (err) {
    if (err instanceof Error && err.message === "Unknown role.") return detail(400, err.message);
    throw err;
  }
}
