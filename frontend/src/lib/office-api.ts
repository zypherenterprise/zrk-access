import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import bcrypt from "bcryptjs";
import { NextResponse } from "next/server";
import { Prisma } from "@prisma/client";
import { cookies } from "next/headers";
import { utcNow } from "@/lib/api-guard";
import { jsonSafe, prisma } from "@/lib/prisma";
import { backendDir } from "@/lib/repo-paths";
import { readSignedSession, type Session } from "@/lib/session";
import { signSession } from "@/lib/session-cookie.mjs";

export const ADMIN_COOKIE = "vision_admin_session";
export const USER_COOKIE = "vision_user_session";
export const MONITOR_COOKIE = "vision_monitor_session";
export const LEGACY_COOKIE = "vision_session";
export const UI_COOKIE = "vision_ui";
export const CSRF_COOKIE = "vision_csrf";

const MAX_AGE = 30 * 24 * 3600;
const VERIFY_FAIL_WINDOW_MIN = 15;
const VERIFY_FAIL_MAX = 5;

export const MIN_PASSWORD_LEN = 8;
export const INACTIVE_MESSAGE =
  "Your account is awaiting administrator approval. Please contact your administrator.";
export const USER_STATUSES = ["pending", "approved", "rejected", "suspended"] as const;

export const PERMISSIONS: { id: string; module: string; name: string }[] = [
  { id: "dashboard.view", module: "Dashboard", name: "View dashboard and live monitor" },
  { id: "activity.view", module: "Activity", name: "View access logs and alerts" },
  { id: "activity.edit", module: "Activity", name: "Dismiss alerts and recaption clips" },
  { id: "employee.view", module: "People", name: "View employees and attendance" },
  { id: "employee.edit", module: "People", name: "Enroll and edit employees" },
  { id: "employee.delete", module: "People", name: "Delete employees and restore enrollment backups" },
  { id: "fleet.view", module: "Fleet", name: "View vehicles and lifters" },
  { id: "fleet.edit", module: "Fleet", name: "Edit vehicles and lifters" },
  { id: "camera.view", module: "Cameras", name: "View cameras" },
  { id: "camera.edit", module: "Cameras", name: "Add and edit cameras and shutters" },
  { id: "camera.delete", module: "Cameras", name: "Delete cameras" },
  { id: "hardware.view", module: "Hardware", name: "View relays, door status, and GPU" },
  { id: "hardware.control", module: "Hardware", name: "Unlock the door and edit relay boards" },
  { id: "hrm.manage", module: "Readers", name: "Configure SpeedFace readers, doors, and shifts" },
  { id: "settings.view", module: "Settings", name: "View settings" },
  { id: "settings.edit", module: "Settings", name: "Change detection, security, and notification settings" },
  { id: "user.manage", module: "Users", name: "Manage users, roles, and site branding" },
];

const PERMISSION_IDS = new Set(PERMISSIONS.map((p) => p.id));
const MONITOR_PERMS = ["dashboard.view", "camera.view", "employee.view"];

const IMPLIES: Record<string, string[]> = {
  "activity.edit": ["activity.view"],
  "employee.edit": ["employee.view"],
  "employee.delete": ["employee.view", "employee.edit"],
  "fleet.edit": ["fleet.view"],
  "camera.edit": ["camera.view"],
  "camera.delete": ["camera.view", "camera.edit"],
  "hardware.control": ["hardware.view"],
  "settings.edit": ["settings.view"],
  "hrm.manage": ["employee.view"],
};

export const NOTIFICATION_EVENTS: { id: string; label: string; group: string; permission: string }[] = [
  { id: "unknown_person", label: "Unknown person", group: "Access", permission: "activity.view" },
  { id: "zone_violation", label: "Zone violation", group: "Access", permission: "activity.view" },
  { id: "fire", label: "Fire detected", group: "Hazards", permission: "activity.view" },
  { id: "smoke", label: "Smoke detected", group: "Hazards", permission: "activity.view" },
  { id: "shutter_open", label: "Shutter left open", group: "Site", permission: "activity.view" },
  { id: "camera_offline", label: "Camera offline", group: "Site", permission: "camera.view" },
  { id: "account_request", label: "Account request", group: "Accounts", permission: "user.manage" },
];

const EVENT_IDS = new Set(NOTIFICATION_EVENTS.map((e) => e.id));
const EMAIL_RE = /^[^@\s]+@[^@\s.]+\.[^@\s]+$/;

const fails = new Map<string, number[]>();

export function cookieSecure(): boolean {
  return ["1", "true", "yes"].includes((process.env.COOKIE_SECURE || "0").toLowerCase());
}

export function signupEnabled(): boolean {
  // Closed by default — match backend/main.py SIGNUP_ENABLED.
  const raw = process.env.VISION_SIGNUP_ENABLED ?? "0";
  return !["0", "false", "no"].includes(raw);
}

function sessionSecret(): string {
  const secret = (process.env.SESSION_SECRET || "").trim();
  if (!secret) throw new Error("SESSION_SECRET missing");
  return secret;
}

export function clientIp(request: Request): string {
  const forwarded = request.headers.get("x-forwarded-for");
  if (forwarded) return forwarded.split(",")[0].trim() || "unknown";
  return "unknown";
}

function pruneFails(key: string, now: number): number[] {
  const windowStart = now - VERIFY_FAIL_WINDOW_MIN * 60;
  const recent = (fails.get(key) || []).filter((t) => t > windowStart);
  fails.set(key, recent);
  return recent;
}

export function lockedOut(key: string): boolean {
  return pruneFails(key, Date.now() / 1000).length >= VERIFY_FAIL_MAX;
}

export function recordFail(key: string): void {
  const now = Date.now() / 1000;
  const recent = pruneFails(key, now);
  recent.push(now);
  fails.set(key, recent);
}

export function retryAfterSeconds(key: string): number {
  const now = Date.now() / 1000;
  const recent = pruneFails(key, now);
  if (!recent.length) return VERIFY_FAIL_WINDOW_MIN * 60;
  const oldest = Math.min(...recent);
  return Math.max(1, Math.floor(oldest + VERIFY_FAIL_WINDOW_MIN * 60 - now));
}

export function loginBucket(ip: string): string {
  return `login:${ip}`;
}

export function lockoutResponse(key: string): NextResponse {
  const retry = retryAfterSeconds(key);
  const minutes = Math.max(1, Math.floor(retry / 60));
  return NextResponse.json(
    { detail: `Too many failed attempts. Try again in ${minutes} minutes.` },
    { status: 429, headers: { "Retry-After": String(retry) } },
  );
}

export function detail(status: number, message: string): NextResponse {
  return NextResponse.json({ detail: message }, { status });
}

export async function readJson(request: Request): Promise<Record<string, unknown> | null> {
  try {
    const body = await request.json();
    if (!body || typeof body !== "object" || Array.isArray(body)) return null;
    return body as Record<string, unknown>;
  } catch {
    return null;
  }
}

export function profilesDir(): string {
  return path.join(backendDir(), "profiles");
}

export function brandingDir(): string {
  return path.join(backendDir(), "branding");
}

export function safeComponent(value: string): boolean {
  return Boolean(value) && !value.includes("..") && !value.includes("/") && !value.includes("\\");
}

export function findAvatar(slug: string): string | null {
  for (const ext of ["jpg", "png"]) {
    const file = path.join(profilesDir(), `${slug}.${ext}`);
    if (fs.existsSync(file)) return file;
  }
  return null;
}

export function findLogo(): string | null {
  for (const ext of ["png", "jpg"]) {
    const file = path.join(brandingDir(), `logo.${ext}`);
    if (fs.existsSync(file)) return file;
  }
  return null;
}

export function logoVersion(file: string | null): string {
  if (!file) return "0";
  try {
    return String(Math.trunc(fs.statSync(file).mtimeMs / 1000));
  } catch {
    return "0";
  }
}

function cookieBase(httpOnly: boolean) {
  return {
    httpOnly,
    sameSite: "lax" as const,
    path: "/",
    maxAge: MAX_AGE,
    secure: cookieSecure(),
  };
}

export function setCookie(res: NextResponse, name: string, value: string, httpOnly: boolean) {
  res.cookies.set({ name, value, ...cookieBase(httpOnly) });
}

export function clearCookie(res: NextResponse, name: string, httpOnly: boolean) {
  res.cookies.set({ name, value: "", ...cookieBase(httpOnly), maxAge: 0 });
}

export function setCsrf(res: NextResponse) {
  setCookie(res, CSRF_COOKIE, crypto.randomBytes(32).toString("hex"), false);
}

export async function ensureCsrf(res: NextResponse) {
  const jar = await cookies();
  if (jar.get(CSRF_COOKIE)?.value) return;
  setCsrf(res);
}

export function checkPassword(password: string, passwordHash: string): boolean {
  try {
    return bcrypt.compareSync(password, passwordHash);
  } catch {
    return false;
  }
}

export function hashPassword(password: string): string {
  return bcrypt.hashSync(password, 12);
}

export function normalizeEmail(email: string): string {
  return (email || "").trim().toLowerCase();
}

export function validEmail(email: string): boolean {
  return EMAIL_RE.test(email) && email.length <= 254;
}

export function validatePinFormat(pin: string): boolean {
  return pin.length >= 4 && pin.length <= 6 && /^\d+$/.test(pin);
}

export async function getSetting(key: string): Promise<string | null> {
  const row = await prisma.system_settings.findUnique({ where: { key } });
  return row ? row.value : null;
}

export async function getSettingUpdatedAt(key: string): Promise<string | null> {
  const row = await prisma.system_settings.findUnique({ where: { key } });
  return row ? row.updated_at : null;
}

export async function setSetting(key: string, value: string): Promise<void> {
  const updated_at = utcNow();
  await prisma.system_settings.upsert({
    where: { key },
    create: { key, value, updated_at },
    update: { value, updated_at },
  });
}

export async function settingVersion(key: string): Promise<number> {
  const raw = await getSetting(key);
  if (!raw) return 1;
  const n = Number.parseInt(raw, 10);
  return Number.isFinite(n) ? Math.max(1, n) : 1;
}

async function bumpVersion(key: string): Promise<number> {
  const next = (await settingVersion(key)) + 1;
  await setSetting(key, String(next));
  return next;
}

/** The administrator signs in with this email. A legacy login name is used only when it is already an email. */
export async function adminEmail(): Promise<string> {
  const stored = normalizeEmail((await getSetting("admin_email")) || "");
  if (validEmail(stored)) return stored;
  const legacy = normalizeEmail((await getSetting("admin_username")) || "");
  return validEmail(legacy) ? legacy : "";
}

export async function verifyAdminLogin(email: string, password: string): Promise<boolean> {
  const hash = await getSetting("admin_password_hash");
  const expected = await adminEmail();
  if (!hash || !expected) return false;
  if (normalizeEmail(email) !== expected) return false;
  return checkPassword(password, hash);
}

export async function updateAdminPassword(current: string, next: string): Promise<number> {
  const hash = await getSetting("admin_password_hash");
  if (!hash || !checkPassword(current, hash)) throw new Error("Current password is incorrect.");
  if (next.length < MIN_PASSWORD_LEN) {
    throw new Error(`Password must be at least ${MIN_PASSWORD_LEN} characters.`);
  }
  if (next === current) throw new Error("New password must be different from the current one.");
  await setSetting("admin_password_hash", hashPassword(next));
  return bumpVersion("admin_session_version");
}

export async function updateAdminEmail(currentPassword: string, newEmail: string): Promise<string> {
  const hash = await getSetting("admin_password_hash");
  if (!hash || !checkPassword(currentPassword, hash)) throw new Error("Current password is incorrect.");
  const cleaned = normalizeEmail(newEmail);
  if (!validEmail(cleaned)) throw new Error("Enter a valid email address.");
  const taken = await prisma.users.findUnique({ where: { email: cleaned }, select: { id: true } });
  if (taken) throw new Error("That email is already used by a user account.");
  const current = await adminEmail();
  if (cleaned === current) return current;
  await setSetting("admin_email", cleaned);
  await bumpVersion("admin_session_version");
  return cleaned;
}

export async function pinConfigured(): Promise<boolean> {
  return Boolean(await getSetting("monitor_pin_hash"));
}

export async function verifyPin(pin: string): Promise<boolean> {
  const hash = await getSetting("monitor_pin_hash");
  if (!hash) return false;
  return checkPassword(pin, hash);
}

export async function updateMonitorPin(pin: string): Promise<number> {
  await setSetting("monitor_pin_hash", hashPassword(pin));
  return bumpVersion("monitor_pin_version");
}

function sign(payload: Record<string, unknown>): string {
  return signSession(payload, sessionSecret());
}

export async function issueAdminCookie(res: NextResponse) {
  const admin_v = await settingVersion("admin_session_version");
  const payload: Record<string, unknown> = { authenticated: true, role: "admin", admin_v };
  setCookie(res, ADMIN_COOKIE, sign(payload), true);
  setCookie(res, UI_COOKIE, "admin", false);
  setCsrf(res);
}

export async function issueMonitorCookie(res: NextResponse) {
  const pin_v = await settingVersion("monitor_pin_version");
  setCookie(
    res,
    MONITOR_COOKIE,
    sign({ authenticated: true, role: "monitor", pin_v }),
    true,
  );
  setCsrf(res);
}

export async function issueUserCookie(
  res: NextResponse,
  user: { id: bigint | number; email: string; bundle: string; session_version: number; role_id: number | null },
) {
  const payload: Record<string, unknown> = {
    authenticated: true,
    role: "user",
    user_id: Number(user.id),
    email: user.email,
    bundle: user.bundle,
    sess_v: Number(user.session_version),
  };
  setCookie(res, USER_COOKIE, sign(payload), true);
  const perms = user.role_id
    ? (
        await prisma.role_permissions.findMany({
          where: { role_id: user.role_id },
          select: { permission: true },
        })
      ).map((p) => p.permission)
    : [];
  setCookie(res, UI_COOKIE, perms.sort().join(",") || "none", false);
  setCsrf(res);
}

export function clearAdminCookie(res: NextResponse) {
  clearCookie(res, ADMIN_COOKIE, true);
  clearCookie(res, LEGACY_COOKIE, true);
  clearCookie(res, UI_COOKIE, false);
}

export function clearUserCookie(res: NextResponse) {
  clearCookie(res, USER_COOKIE, true);
  clearCookie(res, UI_COOKIE, false);
}

export function clearMonitorCookie(res: NextResponse) {
  clearCookie(res, MONITOR_COOKIE, true);
  clearCookie(res, LEGACY_COOKIE, true);
}

export type UserClaims = { user_id: number; email: string };

export async function readUserClaims(): Promise<UserClaims | null> {
  const secret = (process.env.SESSION_SECRET || "").trim();
  if (!secret) return null;
  const jar = await cookies();
  const data = readSignedSession(jar.get(USER_COOKIE)?.value, secret);
  if (!data || data.role !== "user" || typeof data.user_id !== "number") return null;
  return { user_id: data.user_id, email: typeof data.email === "string" ? data.email : "" };
}

export async function actorOf(session: Session): Promise<string> {
  if (session.role === "admin") return (await adminEmail()) || "admin";
  const claims = await readUserClaims();
  return claims?.email || "admin";
}

const userPublicSelect = {
  id: true,
  email: true,
  name: true,
  bundle: true,
  role_id: true,
  status: true,
  avatar_ext: true,
  created_at: true,
  reviewed_at: true,
  reviewed_by: true,
  last_login_at: true,
  session_version: true,
} as const;

type UserRow = {
  id: bigint;
  email: string;
  name: string;
  bundle: string;
  role_id: number | null;
  status: string;
  avatar_ext: string;
  created_at: string;
  reviewed_at: string;
  reviewed_by: string;
  last_login_at: string;
  session_version?: number;
  password_hash?: string;
};

export function publicUser(row: UserRow, primaryId?: bigint | null) {
  return {
    id: row.id,
    email: row.email,
    name: row.name,
    bundle: row.bundle,
    role_id: row.role_id,
    status: row.status,
    avatar_ext: row.avatar_ext,
    created_at: row.created_at,
    reviewed_at: row.reviewed_at,
    reviewed_by: row.reviewed_by,
    last_login_at: row.last_login_at,
    primary: primaryId != null && row.id === primaryId,
  };
}

/** The earliest account. User management cannot edit, delete, or deactivate it. */
export async function primaryUserId(): Promise<bigint | null> {
  const row = await prisma.users.findFirst({ orderBy: { id: "asc" }, select: { id: true } });
  return row?.id ?? null;
}

export async function isPrimaryUser(id: number): Promise<boolean> {
  const first = await primaryUserId();
  return first != null && first === BigInt(id);
}

export const PRIMARY_LOCKED = "The first account cannot be changed from user management.";

async function refusePrimary(id: number) {
  if (await isPrimaryUser(id)) throw new Error(PRIMARY_LOCKED);
}

export async function getUserByEmail(email: string): Promise<(UserRow & { password_hash: string; session_version: number }) | null> {
  return prisma.users.findUnique({ where: { email: normalizeEmail(email) } });
}

export async function getUserById(id: number) {
  const row = await prisma.users.findUnique({ where: { id: BigInt(id) }, select: userPublicSelect });
  return row ? publicUser(row, await primaryUserId()) : null;
}

export async function listUsers(status: string) {
  const rows = await prisma.users.findMany({
    where: status ? { status } : undefined,
    select: userPublicSelect,
  });
  rows.sort((a, b) => {
    const ap = a.status === "pending" ? 0 : 1;
    const bp = b.status === "pending" ? 0 : 1;
    if (ap !== bp) return ap - bp;
    return b.created_at.localeCompare(a.created_at);
  });
  const first = await primaryUserId();
  return rows.map((row) => publicUser(row, first));
}

export async function countPending(): Promise<number> {
  return prisma.users.count({ where: { status: "pending" } });
}

export async function createSignup(name: string, email: string, password: string) {
  try {
    const row = await prisma.users.create({
      data: {
        email: normalizeEmail(email),
        name: name.trim(),
        password_hash: hashPassword(password),
        bundle: "viewer",
        status: "pending",
        created_at: utcNow(),
      },
      select: userPublicSelect,
    });
    return publicUser(row);
  } catch (err) {
    if (err instanceof Prisma.PrismaClientKnownRequestError && err.code === "P2002") return null;
    throw err;
  }
}

export async function createApproved(
  name: string,
  email: string,
  password: string,
  roleId: number | null,
  createdBy: string,
) {
  if (roleId != null && !(await getRole(roleId))) throw new Error("Unknown role.");
  const now = utcNow();
  try {
    const row = await prisma.users.create({
      data: {
        email: normalizeEmail(email),
        name: name.trim(),
        password_hash: hashPassword(password),
        bundle: "",
        role_id: roleId,
        status: "approved",
        created_at: now,
        reviewed_at: now,
        reviewed_by: createdBy,
      },
      select: userPublicSelect,
    });
    return publicUser(row);
  } catch (err) {
    if (err instanceof Prisma.PrismaClientKnownRequestError && err.code === "P2002") return null;
    throw err;
  }
}

async function updateUser(id: number, data: Prisma.usersUpdateInput, bump: boolean) {
  const existing = await prisma.users.findUnique({ where: { id: BigInt(id) }, select: { id: true } });
  if (!existing) return null;
  const row = await prisma.users.update({
    where: { id: BigInt(id) },
    data: bump ? { ...data, session_version: { increment: 1 } } : data,
    select: userPublicSelect,
  });
  return publicUser(row);
}

export async function approveUser(id: number, roleId: number | null, reviewer: string) {
  await refusePrimary(id);
  if (roleId != null && !(await getRole(roleId))) throw new Error("Unknown role.");
  return updateUser(
    id,
    { status: "approved", role_id: roleId, reviewed_at: utcNow(), reviewed_by: reviewer },
    true,
  );
}

export async function rejectUser(id: number, reviewer: string) {
  await refusePrimary(id);
  return updateUser(id, { status: "rejected", reviewed_at: utcNow(), reviewed_by: reviewer }, true);
}

export async function setUserStatus(id: number, status: string, reviewer: string) {
  await refusePrimary(id);
  if (!USER_STATUSES.includes(status as (typeof USER_STATUSES)[number])) throw new Error("Invalid status.");
  return updateUser(id, { status, reviewed_at: utcNow(), reviewed_by: reviewer }, true);
}

export async function setUserRole(id: number, roleId: number | null, reviewer: string) {
  await refusePrimary(id);
  if (roleId != null && !(await getRole(roleId))) throw new Error("Unknown role.");
  return updateUser(id, { role_id: roleId, reviewed_at: utcNow(), reviewed_by: reviewer }, true);
}

export async function setUserName(id: number, name: string) {
  await refusePrimary(id);
  return updateUser(id, { name: name.trim() }, false);
}

export async function setUserAvatarExt(id: number, ext: string) {
  await refusePrimary(id);
  return updateUser(id, { avatar_ext: ext }, false);
}

export async function setUserEmail(id: number, currentPassword: string, newEmail: string): Promise<string> {
  await refusePrimary(id);
  const row = await prisma.users.findUnique({ where: { id: BigInt(id) } });
  if (!row || !checkPassword(currentPassword, row.password_hash)) {
    throw new Error("Current password is incorrect.");
  }
  const cleaned = normalizeEmail(newEmail);
  if (!validEmail(cleaned)) throw new Error("Enter a valid email address.");
  if (cleaned === row.email) return cleaned;
  const taken = await prisma.users.findUnique({ where: { email: cleaned }, select: { id: true } });
  if (taken) throw new Error("That email is already used by a user account.");
  await updateUser(id, { email: cleaned }, true);
  return cleaned;
}

export async function setUserPassword(id: number, password: string) {
  return updateUser(id, { password_hash: hashPassword(password) }, true);
}

export async function touchLogin(id: number) {
  await prisma.users.update({ where: { id: BigInt(id) }, data: { last_login_at: utcNow() } });
}

export async function deleteUser(id: number) {
  await refusePrimary(id);
  const existing = await getUserById(id);
  if (!existing) return null;
  await prisma.users.delete({ where: { id: BigInt(id) } });
  return existing;
}

export async function userForCookie(email: string) {
  return prisma.users.findUnique({
    where: { email: normalizeEmail(email) },
    select: { id: true, email: true, bundle: true, session_version: true, role_id: true },
  });
}

export async function createAlert(type: string, severity: string, description: string) {
  await prisma.alerts.create({
    data: { type, severity, description, gate: "", timestamp: utcNow(), dismissed: 0 },
  });
}

async function notificationEnabled(eventType: string): Promise<boolean> {
  const row = await prisma.notification_settings.findUnique({ where: { event_type: eventType } });
  if (!row) return true;
  return Boolean(row.send_in_app);
}

async function notificationRecipients(perms: string[]): Promise<string[]> {
  if (!perms.length) return ["admin"];
  const links = await prisma.role_permissions.findMany({
    where: { permission: { in: perms } },
    select: { role_id: true },
  });
  const roleIds = [...new Set(links.map((l) => l.role_id))];
  if (!roleIds.length) return ["admin"];
  const holders = await prisma.users.findMany({
    where: { status: "approved", role_id: { in: roleIds } },
    select: { id: true },
  });
  return ["admin", ...holders.map((u) => `u:${Number(u.id)}`)];
}

export async function notify(
  eventType: string,
  title: string,
  message = "",
  entityType = "",
  entityId = "",
) {
  if (!EVENT_IDS.has(eventType)) return;
  if (!(await notificationEnabled(eventType))) return;
  const perm = NOTIFICATION_EVENTS.find((e) => e.id === eventType)?.permission || "";
  const holder = new Set<string>([perm]);
  for (const [strong, implied] of Object.entries(IMPLIES)) {
    if (implied.includes(perm) || perm === strong) holder.add(strong);
  }
  const recipients = await notificationRecipients([...holder].sort());
  const created_at = utcNow();
  if (!recipients.length) return;
  await prisma.app_notifications.createMany({
    data: recipients.map((recipient) => ({
      recipient,
      type: eventType,
      title,
      message,
      entity_type: entityType,
      entity_id: entityId,
      is_read: 0,
      created_at,
    })),
  });
}

export async function notificationCatalog() {
  const saved = await prisma.notification_settings.findMany();
  const byType = new Map(saved.map((r) => [r.event_type, Boolean(r.send_in_app)]));
  return NOTIFICATION_EVENTS.map((event) => ({
    ...event,
    send_in_app: byType.has(event.id) ? byType.get(event.id) : true,
  }));
}

export async function saveNotificationSettings(rows: unknown[]) {
  const clean: { event_type: string; send_in_app: number }[] = [];
  for (const row of rows) {
    if (!row || typeof row !== "object") continue;
    const item = row as Record<string, unknown>;
    const eventType = String(item.event_type || item.id || "");
    if (!EVENT_IDS.has(eventType)) continue;
    const raw = item.send_in_app;
    const send = raw === undefined ? true : Boolean(raw);
    clean.push({ event_type: eventType, send_in_app: send ? 1 : 0 });
  }
  if (clean.length) {
    await prisma.$transaction(
      clean.map((row) =>
        prisma.notification_settings.upsert({
          where: { event_type: row.event_type },
          create: row,
          update: { send_in_app: row.send_in_app },
        }),
      ),
    );
  }
  return notificationCatalog();
}

export function recipientKey(session: Session, userId: number | null): string {
  if (session.role === "admin") return "admin";
  if (session.role === "user" && userId) return `u:${userId}`;
  return "";
}

export async function listNotifications(key: string, limit: number) {
  if (!key) return { notifications: [], unread: 0 };
  const [notifications, unread] = await Promise.all([
    prisma.app_notifications.findMany({
      where: { recipient: key },
      orderBy: { id: "desc" },
      take: limit,
      select: {
        id: true,
        type: true,
        title: true,
        message: true,
        entity_type: true,
        entity_id: true,
        is_read: true,
        created_at: true,
      },
    }),
    prisma.app_notifications.count({ where: { recipient: key, is_read: 0 } }),
  ]);
  return { notifications, unread };
}

export async function markNotificationsRead(key: string, ids: number[] | null) {
  if (!key) return;
  if (ids && ids.length) {
    await prisma.app_notifications.updateMany({
      where: { recipient: key, id: { in: ids.map((id) => BigInt(id)) } },
      data: { is_read: 1 },
    });
    return;
  }
  await prisma.app_notifications.updateMany({ where: { recipient: key }, data: { is_read: 1 } });
}

async function permissionsForRole(roleId: number | bigint | null): Promise<string[]> {
  if (!roleId) return [];
  const rows = await prisma.role_permissions.findMany({
    where: { role_id: Number(roleId) },
    orderBy: { permission: "asc" },
    select: { permission: true },
  });
  return rows.map((r) => r.permission);
}

export async function listRoles() {
  const roles = await prisma.roles.findMany({ orderBy: { name: "asc" } });
  const counts = await prisma.users.groupBy({
    by: ["role_id"],
    where: { role_id: { not: null } },
    _count: { _all: true },
  });
  const countBy = new Map(counts.map((c) => [c.role_id, c._count._all]));
  const out = [];
  for (const role of roles) {
    out.push({
      ...role,
      permissions: await permissionsForRole(role.id),
      user_count: countBy.get(Number(role.id)) || 0,
    });
  }
  return out;
}

export async function getRole(roleId: number) {
  const role = await prisma.roles.findUnique({ where: { id: BigInt(roleId) } });
  if (!role) return null;
  return { ...role, permissions: await permissionsForRole(role.id) };
}

function cleanPerms(perms: unknown): string[] {
  if (!Array.isArray(perms)) return [];
  return [...new Set(perms.filter((p): p is string => typeof p === "string" && PERMISSION_IDS.has(p)))].sort();
}

export async function saveRole(name: string, description: string, perms: unknown, roleId: number | null) {
  const clean = cleanPerms(perms);
  const now = utcNow();
  const role = await prisma.$transaction(async (tx) => {
    const saved = roleId
      ? await tx.roles.update({
          where: { id: BigInt(roleId) },
          data: { name: name.trim(), description: description.trim(), updated_at: now },
        })
      : await tx.roles.create({
          data: { name: name.trim(), description: description.trim(), created_at: now, updated_at: now },
        });
    const rid = Number(saved.id);
    await tx.role_permissions.deleteMany({ where: { role_id: rid } });
    if (clean.length) {
      await tx.role_permissions.createMany({
        data: clean.map((permission) => ({ role_id: rid, permission })),
      });
    }
    return saved;
  });
  return { ...role, permissions: clean };
}

export async function removeRole(roleId: number) {
  const id = BigInt(roleId);
  await prisma.$transaction([
    prisma.users.updateMany({ where: { role_id: roleId }, data: { role_id: null } }),
    prisma.role_permissions.deleteMany({ where: { role_id: roleId } }),
    prisma.roles.delete({ where: { id } }),
  ]);
}

export function json(body: unknown, status = 200, extra?: HeadersInit) {
  return NextResponse.json(jsonSafe(body), { status, headers: extra });
}

export async function brandingPayload() {
  const logo = findLogo();
  return {
    name: (await getSetting("brand_name")) || "ZRK Access",
    tagline: (await getSetting("brand_tagline")) || "Access Control",
    logo_url: logo ? "/api/branding/logo" : "",
    logo_version: logo ? logoVersion(logo) : "",
    updated_at: await getSettingUpdatedAt("brand_name"),
  };
}

export function allPermissionIds(): string[] {
  return PERMISSIONS.map((p) => p.id);
}

export function monitorPermissionIds(): string[] {
  return [...MONITOR_PERMS];
}

export async function proxyBackend(request: Request, pathWithQuery: string): Promise<NextResponse> {
  const base = process.env.BACKEND_URL || "http://127.0.0.1:8000";
  const headers = new Headers();
  for (const name of ["cookie", "content-type", "x-csrf-token"]) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }
  const init: RequestInit = { method: request.method, headers };
  if (request.method !== "GET" && request.method !== "HEAD") {
    init.body = await request.arrayBuffer();
  }
  let upstream: Response;
  try {
    upstream = await fetch(`${base}${pathWithQuery}`, init);
  } catch {
    return NextResponse.json({ detail: "Image service unavailable." }, { status: 502 });
  }
  const outHeaders = new Headers();
  const contentType = upstream.headers.get("content-type");
  if (contentType) outHeaders.set("content-type", contentType);
  const cache = upstream.headers.get("cache-control");
  if (cache) outHeaders.set("cache-control", cache);
  const res = new NextResponse(await upstream.arrayBuffer(), { status: upstream.status, headers: outHeaders });
  const setCookies = typeof upstream.headers.getSetCookie === "function" ? upstream.headers.getSetCookie() : [];
  for (const cookie of setCookies) res.headers.append("set-cookie", cookie);
  return res;
}

export function passwordErrorStatus(message: string): number {
  return message.toLowerCase().includes("incorrect") ? 401 : 400;
}
