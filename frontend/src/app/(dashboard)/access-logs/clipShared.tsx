"use client";

/**
 * Shared between the Clips grid (ClipsView) and the expanded card
 * (ClipDetailsDialog).
 *
 * It lives in its own file purely to avoid a circular import, the grid renders
 * the dialog, so the dialog cannot import the grid. Keeping the `Clip` shape and
 * the formatting helpers here is also what stops a card and its own detail view
 * from spelling the same person, time or status two different ways.
 */

import { API_BASE } from "@/lib/api";
import { HazardChip, type HazardFlag } from "@/lib/accessLogDisplay";

export type { HazardFlag };

export interface Clip {
  id:                 number;
  camera_id:          number | null;
  start_ts:           string;
  end_ts:             string;
  duration_ms:        number;
  frame_count:        number;
  path:               string;
  poster:             string;
  camera_name:        string | null;
  camera_gate_label:  string | null;
  detections:         number;
  authorized_count:   number;
  unauthorized_count: number;
  missing_count:      number;
  names:              string[];
  /** What the PIPELINE established, who was recognized, how the door
   *  responded, which gate. Authoritative, always present, derived on read
   *  (backend/clip_description.py). */
  description:        string;
  /** What a VISION MODEL saw, clothing, a bag, two people walking together.
   *  Appearance only: it never states identity, authorization or what the door
   *  did, all three of which `description` already knows for certain. Empty
   *  when captioning is off, still queued, or failed
   *  (backend/caption_worker.py). */
  caption:            string;
  /** pending | ready | failed | skipped | disabled */
  caption_status:     string;
  /** Dangerous items on this clip. Each flag names its own SOURCE: `detector`
   *  is the fire/smoke pipeline (confirmed), `description` is a watch-list
   *  word matched in `caption` above (a hint from a model that confabulates).
   *  Rendering them alike would make a guess look like a finding, see
   *  `@/lib/accessLogDisplay` and docs/hazard-flagging.md. */
  flags:              HazardFlag[];
}

export const media = (fn: string, w?: number) => {
  const base = `${API_BASE}/api/clips/media/${fn}`;
  return w ? `${base}?w=${w}` : base;
};

/** Grid uses a lighter poster; player still uses full MP4. */
export const clipPoster = (c: Clip, w = 480) => (c.poster ? media(c.poster, w) : null);

export function parseTs(ts: string): Date {
  return new Date(ts.replace(" ", "T") + "Z");
}
export function fmtTime(ts: string): string {
  return parseTs(ts).toLocaleTimeString("en-US", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}
export function fmtDate(ts: string): string {
  return parseTs(ts).toLocaleDateString("en-US", { month: "short", day: "numeric" });
}
export function titleName(n: string): string {
  return n === "Unknown" ? "Unknown" : n.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
}

export function clipTitle(c: Clip): string {
  if (c.names.length === 0) return "Motion event";
  if (c.names.length === 1) return titleName(c.names[0]);
  return `${c.names.length} people`;
}

/** The worker has not resolved this clip yet, so a caption may still arrive. */
export const captionIsPending = (c: Clip) => c.caption_status === "pending";

export function StatusPills({ c }: { c: Clip }) {
  return (
    <div className="flex items-center gap-1.5 flex-wrap">
      {/* Hazards lead, same ordering rule clip_description.py uses for its
          sentence: they outrank any door event in the same window. */}
      {(c.flags ?? []).map((f) => (
        <HazardChip key={`${f.source}:${f.label}`} flag={f} />
      ))}
      {c.authorized_count > 0 && (
        <span className="inline-flex items-center gap-1 rounded-full border border-success/20 bg-success/10 text-success text-[11px] font-medium px-2 py-0.5">
          ✓ {c.authorized_count} authorized
        </span>
      )}
      {c.unauthorized_count > 0 && (
        <span className="inline-flex items-center gap-1 rounded-full border border-warning/20 bg-warning/10 text-warning text-[11px] font-medium px-2 py-0.5">
          ⚠ {c.unauthorized_count} zone violation
        </span>
      )}
      {c.missing_count > 0 && (
        <span className="inline-flex items-center gap-1 rounded-full border border-destructive/20 bg-destructive/10 text-destructive text-[11px] font-medium px-2 py-0.5">
          ⚠ {c.missing_count} unknown
        </span>
      )}
    </div>
  );
}
