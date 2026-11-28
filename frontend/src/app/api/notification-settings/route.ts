import { guard } from "@/lib/api-guard";
import { isSession } from "@/lib/session";
import { detail, json, notificationCatalog, readJson, saveNotificationSettings } from "@/lib/office-api";

export const runtime = "nodejs";

export async function GET(request: Request) {
  const gate = await guard("settings.view", request);
  if (!isSession(gate)) return gate;
  return json({ events: await notificationCatalog() });
}

export async function PUT(request: Request) {
  const gate = await guard("settings.edit", request);
  if (!isSession(gate)) return gate;
  const body = await readJson(request);
  if (!body || !Array.isArray(body.events)) return detail(422, "Invalid request.");
  return json({ events: await saveNotificationSettings(body.events) });
}
