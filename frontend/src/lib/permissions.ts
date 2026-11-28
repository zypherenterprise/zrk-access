/**
 * Access bundles. Viewer < Operator < Manager < Admin (cumulative).
 *
 * MIRRORS backend/permissions.py. Change one, change the other. The backend is
 * the authority: everything here only decides what to *render* and where to
 * *redirect*. A hidden sidebar link is not a security boundary, the API map in
 * backend/permissions.py is.
 */

export type Bundle = "viewer" | "operator" | "manager" | "admin";

export const BUNDLE_RANK: Record<string, number> = {
  viewer: 1,
  operator: 2,
  manager: 3,
  admin: 4,
};

/** Bundles an administrator may assign. "admin" is absent by design, that rank
 *  belongs only to the env-based administrator, and the API rejects it too. */
export const ASSIGNABLE_BUNDLES = ["viewer", "operator", "manager"] as const;
export type AssignableBundle = (typeof ASSIGNABLE_BUNDLES)[number];

export function hasBundle(actual: string | undefined, required: string): boolean {
  return (BUNDLE_RANK[actual ?? ""] ?? 0) >= (BUNDLE_RANK[required] ?? 99);
}

/**
 * What each bundle hands out, in the operator's own words.
 *
 * The user-management UI renders these next to every option: an administrator
 * should never have to infer what a bundle name grants. `inherits` is what makes
 * the cumulative model legible, "Operator" alone reads like it might *replace*
 * Viewer rather than extend it.
 */
export const BUNDLE_INFO: {
  id: AssignableBundle;
  label: string;
  summary: string;
  grants: string[];
  inherits?: AssignableBundle;
}[] = [
  {
    id: "viewer",
    label: "Viewer",
    summary: "Watch the gate and see the overview.",
    grants: ["Dashboard", "Live Monitor"],
  },
  {
    id: "operator",
    label: "Operator",
    summary: "Day-to-day gate operation: people, vehicles, lifters, logs and alerts.",
    grants: ["Employees", "Attendance (daily sheet & punch log)", "Fleet (vehicles & lifters)", "Access Logs", "Alerts"],
    inherits: "viewer",
  },
  {
    id: "manager",
    label: "Manager",
    summary: "Configure the system: cameras, relay hardware, zones and detection settings.",
    grants: ["Cameras", "Hardware (camera relays)", "SpeedFace-V5L", "Hours (shifts and door unlock)", "Settings: Zones, Detection, Security, Hardware status, GPU"],
    inherits: "operator",
  },
];

export function bundleLabel(bundle: string | undefined): string {
  if (bundle === "admin") return "Administrator";
  return BUNDLE_INFO.find((b) => b.id === bundle)?.label ?? "No access";
}

/** Every page a bundle grants, lower tiers included, for the "clearly listed"
 *  summary shown after an admin picks a bundle. */
export function grantsFor(bundle: string): string[] {
  const rank = BUNDLE_RANK[bundle] ?? 0;
  return BUNDLE_INFO.filter((b) => BUNDLE_RANK[b.id] <= rank).flatMap((b) => b.grants);
}

/**
 * Route → minimum bundle. Longest matching prefix wins, same rule as the
 * backend map.
 *
 * `/monitor` is special: it stays publicly reachable behind the PIN gate
 * (kiosk tablets have no account), so "viewer" here means "a signed-in Viewer
 * skips the PIN", not "only Viewers may reach it". It is therefore NOT listed
 * as a guarded route.
 */
export const ROUTE_BUNDLE: Record<string, Bundle> = {
  "/dashboard": "viewer",
  "/employees": "operator",
  "/employees/enroll": "operator",
  // ZK FP/face: enroll on the reader; ZRK Access harvests automatically.
  "/hrm/attendance": "operator",
  "/hrm/logs": "operator",
  "/hrm/devices": "manager",
  "/hrm/access": "manager",
  "/hrm/shifts": "manager",
  "/hrm": "operator",
  "/vehicles": "operator",
  "/lifters": "operator",
  "/access-logs": "operator",
  "/alerts": "operator",
  "/cameras": "manager",
  "/hardware": "manager",
  "/zones": "manager",
  "/settings": "manager",
};

export function requiredBundleForRoute(pathname: string): Bundle | null {
  let best: { prefix: string; bundle: Bundle } | null = null;
  for (const [prefix, bundle] of Object.entries(ROUTE_BUNDLE)) {
    if (pathname === prefix || pathname.startsWith(prefix + "/")) {
      if (!best || prefix.length > best.prefix.length) best = { prefix, bundle };
    }
  }
  return best?.bundle ?? null;
}

/** Permission id required to open a page. Longest prefix wins. */
export const ROUTE_PERMISSION: Record<string, string> = {
  "/dashboard": "dashboard.view",
  "/employees": "employee.view",
  "/employees/enroll": "employee.edit",
  "/hrm/attendance": "employee.view",
  "/hrm/logs": "employee.view",
  "/hrm/devices": "hrm.manage",
  "/hrm/access": "hrm.manage",
  "/hrm/shifts": "hrm.manage",
  "/hrm": "employee.view",
  "/vehicles": "fleet.view",
  "/lifters": "fleet.view",
  "/activity": "activity.view",
  "/access-logs": "activity.view",
  "/alerts": "activity.view",
  "/cameras": "camera.view",
  "/hardware": "hardware.view",
  "/zones": "settings.view",
  "/settings": "settings.view",
  "/users": "user.manage",
  "/roles": "user.manage",
};

const LEGACY_RANK: Record<string, string> = {
  viewer: "dashboard.view",
  operator: "activity.view",
  manager: "settings.edit",
  admin: "user.manage",
};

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

export function expandPermissions(held: string[]): Set<string> {
  const out = new Set(held);
  let grew = true;
  while (grew) {
    grew = false;
    for (const perm of [...out]) {
      for (const extra of IMPLIES[perm] ?? []) {
        if (!out.has(extra)) {
          out.add(extra);
          grew = true;
        }
      }
    }
  }
  return out;
}

export function allows(held: string[] | undefined, required: string, isAdmin = false): boolean {
  if (isAdmin || held?.includes("*")) return true;
  const perm = LEGACY_RANK[required] ?? required;
  return expandPermissions(held ?? []).has(perm);
}

export function requiredPermissionForRoute(pathname: string): string | null {
  let best: { prefix: string; permission: string } | null = null;
  for (const [prefix, permission] of Object.entries(ROUTE_PERMISSION)) {
    if (pathname === prefix || pathname.startsWith(prefix + "/")) {
      if (!best || prefix.length > best.prefix.length) best = { prefix, permission };
    }
  }
  return best?.permission ?? null;
}

export function canAccessRoute(
  access: string | string[] | undefined,
  pathname: string,
  isAdmin = false,
): boolean {
  const required = requiredPermissionForRoute(pathname);
  if (!required) return true;
  if (access === "admin" || isAdmin) return true;
  const held = Array.isArray(access)
    ? access
    : (access ?? "").split(",").map((s) => s.trim()).filter(Boolean);
  return allows(held, required, false);
}

/** First page this permission set can open. */
export function landingRouteFor(access: string | string[] | undefined, isAdmin = false): string {
  if (canAccessRoute(access, "/dashboard", isAdmin)) return "/dashboard";
  for (const path of Object.keys(ROUTE_PERMISSION)) {
    if (canAccessRoute(access, path, isAdmin)) return path;
  }
  return "/monitor";
}
