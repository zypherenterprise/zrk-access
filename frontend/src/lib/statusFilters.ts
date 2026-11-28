/**
 * Access outcome filter shared by Access Logs and Clips, so both sections
 * expose the exact same status tabs (see database.ACCESS_STATUSES / FIRE_STATUSES).
 */
export type AccessStatusFilter =
  | "all" | "granted" | "zone_violation" | "denied" | "fire" | "smoke" | "shutter";

export const ACCESS_STATUS_TABS: { value: AccessStatusFilter; label: string }[] = [
  { value: "all",            label: "All"            },
  { value: "granted",        label: "Authorized"     },
  { value: "zone_violation", label: "Zone Violation" },
  { value: "denied",         label: "Unknown"        },
  { value: "fire",           label: "Fire"           },
  { value: "smoke",          label: "Smoke"          },
  // ONE tab covering both shutter_open and shutter_closed: an operator asking
  // for "Shutter" wants the whole story, not half of it. See
  // database.SHUTTER_STATUSES / _SHUTTER_ONLY_SQL.
  { value: "shutter",        label: "Shutter"        },
];
