import { NextResponse } from "next/server";
import {
  MIN_PASSWORD_LEN,
  createAlert,
  createSignup,
  detail,
  normalizeEmail,
  notify,
  readJson,
  signupEnabled,
  validEmail,
} from "@/lib/office-api";

export const runtime = "nodejs";

const SUCCESS = {
  success: true,
  message:
    "Request submitted. An administrator will review your account. You'll be able to sign in once it's approved.",
};

export async function POST(request: Request) {
  if (!signupEnabled()) return detail(403, "Self sign-up is disabled on this system.");
  const body = await readJson(request);
  if (!body || typeof body.name !== "string" || typeof body.email !== "string" || typeof body.password !== "string") {
    return detail(422, "Invalid request.");
  }
  const name = body.name.trim();
  const email = normalizeEmail(body.email);
  if (!name) return detail(400, "Please enter your name.");
  if (!validEmail(email)) return detail(400, "Please enter a valid email address.");
  if (body.password.length < MIN_PASSWORD_LEN) {
    return detail(400, `Password must be at least ${MIN_PASSWORD_LEN} characters.`);
  }
  const created = await createSignup(name, email, body.password);
  if (created) {
    await createAlert("user_access", "low", `Access request from ${name} <${email}> is awaiting review.`);
    await notify(
      "account_request",
      "Account request",
      `${name} (${email}) is waiting for a role.`,
      "user",
      String(created.id ?? ""),
    );
  }
  return NextResponse.json(SUCCESS);
}
