/**
 * Shared status/thumbnail/time-ago presentation logic for access-log rows.
 * Used by both the dashboard "Recent Activity" cards and the Access Logs
 * table so a given event always looks (and links) the same way everywhere.
 */
import {
  ShieldCheck, ShieldX, UserX, Flame, CloudFog, Sparkles, AlertTriangle, Swords,
  DoorOpen, DoorClosed,
} from "lucide-react";
import { API_BASE } from "@/lib/api";

export interface AccessLogRowLike {
  name:            string;
  employee_key?:   string;
  source?:         string;   // "camera" | "zkteco"
  access_status?:  string;   // "authorized" | "unauthorized" | "missing" | "fire" | "smoke"
                             //   | "shutter_open" | "shutter_closed"
  authorized?:     number;   // legacy fallback when access_status is absent
  face_image?:     string;   // captured camera snapshot filename
  /** Only present when this event landed inside a READY recorded clip, a
   *  still-recording or failed clip is never surfaced here (see
   *  database.py::get_access_logs), so callers can treat a present
   *  `clip_path` as "safe to play" without re-checking status. */
  clip_path?:        string;
  clip_poster?:      string;
  clip_duration_ms?: number;
  /** Dangerous items on this event, see HazardFlag. */
  flags?:            HazardFlag[];
}

/* ── Hazard flags ──────────────────────────────────────────────────────────
 *
 * A flag records that something was DETECTED or MENTIONED. It never asserts
 * that a weapon was present, and `source` is what carries that difference:
 *
 *   detector    the fire/smoke pipeline confirmed it (temporal k-of-n gate)
 *   description a watch-list word matched the machine-generated AI description
 *
 * ! These two must NEVER render alike. The description source is a small
 *   vision model documented to confabulate, it has reported a cigarette in
 *   an empty hand on this very deployment. Rendering its guess with the same
 *   weight as a confirmed detection is how an audit log stops being trusted.
 *   See backend/hazard_flags.py and docs/hazard-flagging.md.
 */
export interface HazardFlag {
  label:  string;                          // "fire" | "smoke" | "knife" | "firearm" | ...
  source: "detector" | "description" | "question";
  term:   string;                          // watch word that matched ("" for detector)
}

const HAZARD_ICONS: Record<string, typeof Flame> = {
  fire:    Flame,
  smoke:   CloudFog,
  knife:   Swords,
  firearm: Swords,
  weapon:  Swords,
};

/** Sentence-cased label: "firearm" -> "Firearm". Unknown operator-added terms
 *  come through as-is, so this must not assume a known vocabulary. */
export function hazardLabel(flag: HazardFlag): string {
  const l = flag.label || "hazard";
  return l.charAt(0).toUpperCase() + l.slice(1);
}

/** Full provenance sentence, used in the expanded clip card and as the
 *  `title` tooltip on the compact chip. */
export function hazardExplanation(flag: HazardFlag): string {
  if (flag.source === "detector") {
    return `Confirmed by the fire & smoke detector, which requires the same region to persist across several frames before reporting.`;
  }
  const term = flag.term ? `the word “${flag.term}”` : "a watched word";
  return `The AI description mentioned ${term}. That description is machine-generated and can be wrong, treat this as a prompt to watch the clip, not as a finding.`;
}

/**
 * One hazard chip. Detector flags are solid and assertive; description flags
 * are outlined, italic and sparkle-marked, the same convention already used
 * for machine-generated caption text elsewhere in the app, so an operator who
 * has learned "sparkles mean a model said this" does not have to learn a
 * second one.
 */
export function HazardChip({ flag, compact = false }: { flag: HazardFlag; compact?: boolean }) {
  const detector = flag.source === "detector";
  const Icon = HAZARD_ICONS[flag.label] ?? AlertTriangle;
  const text = detector ? `${hazardLabel(flag)} detected` : `Mentions: ${flag.label}`;
  return (
    <span
      title={hazardExplanation(flag)}
      className={
        "inline-flex items-center gap-1 rounded-full text-[11px] font-medium max-w-full " +
        (compact ? "px-1.5 py-0.5 " : "px-2 py-0.5 ") +
        (detector
          ? "bg-destructive text-white shadow-sm"
          : "border border-warning/40 bg-warning/10 text-warning italic")
      }
    >
      {detector
        ? <Icon size={11} className="shrink-0" />
        : <Sparkles size={11} className="shrink-0" />}
      <span className="truncate">{text}</span>
    </span>
  );
}

/**
 * Options for the "flagged clips" filter, kept HERE beside the chips so the
 * vocabulary an operator filters by and the vocabulary they see rendered come
 * from one place, the same reason this file exists at all.
 *
 * `""` means no filter and `"any"` means "carries at least one flag, from
 * either source". The named labels are the built-in ones from
 * backend/hazard_flags.py::_LABEL_ORDER.
 *
 * ! Operator-added custom watch terms (e.g. "crowbar") become their own labels
 *   server-side and are filterable by name, but they deliberately do NOT appear
 *   in this list: reading them would need GET /api/caption/hazards, which is
 *   manager-gated, and this filter renders for operators. "Flagged (any)"
 *   reaches those clips, which is what matters.
 */
export const HAZARD_FILTER_OPTIONS: { value: string; label: string }[] = [
  { value: "",        label: "All clips" },
  { value: "any",     label: "Flagged only" },
  { value: "fire",    label: "Fire" },
  { value: "smoke",   label: "Smoke" },
  { value: "firearm", label: "Firearm" },
  { value: "knife",   label: "Knife" },
  { value: "weapon",  label: "Weapon" },
];

/** Chips for a row/clip, or null when there are none, lets callers write
 *  `{hazardChips(row.flags)}` without a length check at every site. */
export function hazardChips(flags?: HazardFlag[], compact = false) {
  if (!flags || flags.length === 0) return null;
  return (
    <div className="flex items-center gap-1 flex-wrap min-w-0">
      {flags.map((f) => (
        <HazardChip key={`${f.source}:${f.label}`} flag={f} compact={compact} />
      ))}
    </div>
  );
}

export type RowStatus =
  | "authorized" | "unauthorized" | "missing"
  | "fire" | "smoke"
  | "shutter_open" | "shutter_closed";

export function resolveStatus(row: AccessLogRowLike): RowStatus {
  if (row.access_status === "authorized")   return "authorized";
  if (row.access_status === "unauthorized") return "unauthorized";
  if (row.access_status === "missing")      return "missing";
  if (row.access_status === "fire")         return "fire";
  if (row.access_status === "smoke")        return "smoke";
  if (row.access_status === "shutter_open")   return "shutter_open";
  if (row.access_status === "shutter_closed") return "shutter_closed";
  return row.authorized === 1 ? "authorized" : "missing";
}

/** Fire/smoke/shutter rows are detections, not people, different treatment for
 *  avatars and CSV export. A shutter has no face to show and no employee page to
 *  link to, exactly like a fire region. */
export function isDetectionRow(row: AccessLogRowLike): boolean {
  const s = resolveStatus(row);
  return s === "fire" || s === "smoke"
      || s === "shutter_open" || s === "shutter_closed";
}

export const STATUS_CONFIG = {
  authorized: {
    label:     "Authorized",
    textColor: "text-success",
    bg:        "bg-success/10",
    border:    "border-success/25",
    avatar:    "bg-success/10 text-success",
    Icon:      ShieldCheck,
  },
  unauthorized: {
    label:     "Zone Violation",
    textColor: "text-warning",
    bg:        "bg-warning/10",
    border:    "border-warning/25",
    avatar:    "bg-warning/10 text-warning",
    Icon:      ShieldX,
  },
  missing: {
    label:     "Unknown Person",
    textColor: "text-destructive",
    bg:        "bg-destructive/10",
    border:    "border-destructive/25",
    avatar:    "bg-destructive/10 text-destructive",
    Icon:      UserX,
  },
  fire: {
    label:     "Fire Detected",
    textColor: "text-destructive",
    bg:        "bg-destructive/15",
    border:    "border-destructive/40",
    avatar:    "bg-destructive/15 text-destructive",
    Icon:      Flame,
  },
  smoke: {
    label:     "Smoke Detected",
    textColor: "text-warning",
    bg:        "bg-warning/10",
    border:    "border-warning/25",
    avatar:    "bg-warning/10 text-warning",
    Icon:      CloudFog,
  },
  // A shutter left open is a state worth acting on, so it reads as a warning;
  // the matching "closed" row is the resolution and stays deliberately quiet,
  // because an operator scanning the timeline is looking for what is still
  // open, not for everything that has already been dealt with.
  shutter_open: {
    label:     "Shutter Open",
    textColor: "text-warning",
    bg:        "bg-warning/10",
    border:    "border-warning/25",
    avatar:    "bg-warning/10 text-warning",
    Icon:      DoorOpen,
  },
  shutter_closed: {
    label:     "Shutter Closed",
    textColor: "text-muted",
    bg:        "bg-muted/10",
    border:    "border-border",
    avatar:    "bg-muted/10 text-muted",
    Icon:      DoorClosed,
  },
} as const;

/** "Alert"-worthy statuses get a distinct badge treatment on the dashboard cards.
 *  `shutter_open` qualifies (it is what the dwell alert fires on); its matching
 *  `shutter_closed` row must NOT, or every resolved event would still shout. */
export function isAlertStatus(status: RowStatus): boolean {
  return status === "unauthorized" || status === "missing"
      || status === "fire" || status === "smoke"
      || status === "shutter_open";
}

export function snapshotUrl(filename: string, w?: number): string {
  const base = `${API_BASE}/api/captured-faces/${filename}`;
  return w ? `${base}?w=${w}` : base;
}

/** Same media route the Clips page uses (`clipShared.tsx::media`), kept as a
 *  separate helper here rather than a shared import so this file (used by
 *  both the dashboard and Access Logs) never has to reach into the Clips
 *  route's local module. */
export function clipMediaUrl(filename: string, w?: number): string {
  const base = `${API_BASE}/api/clips/media/${filename}`;
  return w ? `${base}?w=${w}` : base;
}

/** List tiles use a small preview; lightbox/detail uses the full original. */
export function logImageSrc(row: AccessLogRowLike, w?: number): string | null {
  if (row.face_image) return snapshotUrl(row.face_image, w);
  const s = resolveStatus(row);
  // Detection rows carry a full-frame snapshot or nothing, never fall through
  // to /api/faces/<name>/photo, which would 404 looking for an employee called
  // "Fire" or "Bay Test opened".
  if (isDetectionRow(row)) return null;
  if (s === "missing" || row.name.toLowerCase() === "unknown") return null;
  const rawName = (row.employee_key && row.employee_key !== "unknown")
    ? row.employee_key
    : row.name.toLowerCase().replace(/\s+/g, "_");
  if (rawName === "unknown") return null;
  const base = `${API_BASE}/api/faces/${rawName}/photo`;
  return w ? `${base}?w=${w}` : base;
}

/** Compact "2m ago" / "3h ago" / "5d ago" relative-time label. */
export function timeAgo(ts: string): string {
  const then = new Date(ts.endsWith("Z") ? ts : `${ts}Z`).getTime();
  const diffSec = Math.max(0, Math.floor((Date.now() - then) / 1000));
  if (diffSec < 5)     return "just now";
  if (diffSec < 60)    return `${diffSec}s ago`;
  const m = Math.floor(diffSec / 60);
  if (m < 60)          return `${m}m ago`;
  const h = Math.floor(m / 60);
  if (h < 24)          return `${h}h ago`;
  const d = Math.floor(h / 24);
  if (d < 30)          return `${d}d ago`;
  const mo = Math.floor(d / 30);
  return `${mo}mo ago`;
}
