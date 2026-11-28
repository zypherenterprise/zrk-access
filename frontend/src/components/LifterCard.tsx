"use client";

/**
 * LifterCard, kiosk overlay for a detected lifter (forklift) zone-
 * authorization event.
 *
 * Deliberately mirrors VehicleCard's/IdentityCard's shape, animation and
 * palette style so the live monitor reads as ONE consistent visual language
 * for "something just happened at the gate", whether that's a face, a
 * plate, or a lifter. Rendered alongside (never merged with) IdentityCard/
 * VehicleCard, a camera can run face + vehicle + lifter together, and an
 * operator should be able to see all three events at once rather than one
 * clobbering another.
 *
 * Five decisions, not four, the extra one (ZONE_VIOLATION) is what makes
 * this card different from VehicleCard: a lifter can be a perfectly valid,
 * active, registered machine and STILL be denied here because it has
 * wandered into a zone it isn't cleared for (or, deny-by-default, has no
 * zone assignment at all). See CLAUDE.md "Lifter zone authorization".
 */

import { Forklift, ShieldAlert, ShieldCheck, ShieldX, X } from "lucide-react";

/* ── Types ──────────────────────────────────────────────────────────────── */

export type LifterDecision = "authorized" | "zone_violation" | "denied" | "unauthorized" | "review_required";

export interface LifterCardProps {
  decision:    LifterDecision;
  tagDisplay:  string;   // "#007" or similar, always shown, it's the real identity
  name?:       string;   // friendly label, may be empty
  lifterType?: string;
  photoUrl?:   string | null;
  confidence?: number;
  reason?:     string;
  onDismiss?:  () => void;
}

/* ── Per-decision palette ────────────────────────────────────────────────── */

const CFG: Record<LifterDecision, {
  accent: string;
  glow:   string;
  label:  string;
  sub:    string;
  Icon:   React.ElementType;
}> = {
  authorized: {
    accent: "#059669",
    glow:   "rgba(5, 150, 105, 0.50)",
    label:  "ZONE CLEARED",
    sub:    "Registered lifter, cleared for this zone",
    Icon:   ShieldCheck,
  },
  zone_violation: {
    accent: "#EA580C",
    glow:   "rgba(234, 88, 12, 0.50)",
    label:  "ZONE VIOLATION",
    sub:    "Registered, but not cleared for this zone",
    Icon:   ShieldAlert,
  },
  denied: {
    accent: "#D97706",
    glow:   "rgba(217, 119, 6, 0.50)",
    label:  "LIFTER DENIED",
    sub:    "Registered, but access suspended",
    Icon:   ShieldX,
  },
  review_required: {
    accent: "#CA8A04",
    glow:   "rgba(202, 138, 4, 0.50)",
    label:  "NEEDS REVIEW",
    sub:    "Possible tag misread, check manually",
    Icon:   ShieldAlert,
  },
  unauthorized: {
    accent: "#DC2626",
    glow:   "rgba(220, 38, 38, 0.50)",
    label:  "NOT REGISTERED",
    sub:    "Tag not found in registry",
    Icon:   ShieldX,
  },
};

/* ── Component ──────────────────────────────────────────────────────────── */

export default function LifterCard({
  decision,
  tagDisplay,
  name,
  lifterType,
  photoUrl,
  confidence,
  reason,
  onDismiss,
}: LifterCardProps) {
  const cfg  = CFG[decision];
  const Icon = cfg.Icon;
  const confPct = Math.round((confidence ?? 0) * 100);

  return (
    <div
      className="rounded-lg overflow-hidden animate-fade-in w-full max-w-[560px] mx-auto max-h-[82dvh] flex flex-col"
      style={{
        background:           "rgba(9, 11, 17, 0.68)",
        backdropFilter:       "blur(20px)",
        WebkitBackdropFilter: "blur(20px)",

        border:     "1px solid rgba(255,255,255,0.15)",
        borderLeft: `7px solid ${cfg.accent}`,

        boxShadow: [
          `0 0 0 1px ${cfg.accent}40`,
          `0 0 34px 4px ${cfg.glow}`,
          `0 16px 48px  rgba(0,0,0,0.70)`,
          `0 32px 96px  rgba(0,0,0,0.52)`,
        ].join(", "),
      }}
    >
      <div style={{ height: "6px", background: cfg.accent }} />

      <div className="flex items-center justify-between px-4 sm:px-7 pt-3.5 sm:pt-4 shrink-0">
        <span className="flex items-center gap-2 text-white/50 text-[10px] sm:text-[12px] font-semibold uppercase tracking-[0.15em] sm:tracking-[0.2em]">
          <span className="dot-live" style={{ background: cfg.accent }} />
          Lifter Detected
        </span>
        {onDismiss && (
          <button
            onClick={onDismiss}
            className="p-1 rounded text-white/40 hover:text-white/90 transition-colors"
            aria-label="Dismiss"
          >
            <X size={18} strokeWidth={1.5} />
          </button>
        )}
      </div>

      <div className="px-4 sm:px-7 pt-3.5 sm:pt-5 pb-4 sm:pb-5 flex flex-col items-center gap-3.5 sm:gap-4 flex-1 min-h-0 overflow-y-auto">
        <div
          className="shrink-0 rounded-lg overflow-hidden w-24 h-24 sm:w-[min(8rem,16vh)] sm:h-[min(8rem,16vh)] md:w-[min(10.5rem,19vh)] md:h-[min(10.5rem,19vh)]"
          style={{
            border:     `4px solid ${cfg.accent}`,
            boxShadow:  `0 6px 22px rgba(0,0,0,0.55), 0 0 0 5px rgba(255,255,255,0.06)`,
            background: "rgba(255,255,255,0.08)",
          }}
        >
          {photoUrl ? (
            /* eslint-disable-next-line @next/next/no-img-element */
            <img
              src={photoUrl}
              alt={tagDisplay}
              className="w-full h-full object-cover"
              style={{ backdropFilter: "none" }}
            />
          ) : (
            <div className="w-full h-full flex items-center justify-center">
              <Forklift size={48} strokeWidth={1} className="text-white/40 sm:w-14 sm:h-14" />
            </div>
          )}
        </div>

        <div className="w-full text-center space-y-2 sm:space-y-2.5">
          <p className="text-white font-bold leading-tight truncate px-2 text-xl sm:text-[1.65rem] md:text-[1.85rem] tracking-wider">
            {tagDisplay}
          </p>

          {(name || lifterType) && (
            <div>
              <p className="text-white/45 text-[11px] uppercase tracking-[0.18em] font-semibold mb-1">
                {decision === "unauthorized" ? "Closest match" : "Registered as"}
              </p>
              <p className="text-white/90 text-base font-medium">
                {[name, lifterType].filter(Boolean).join(" · ") || "-"}
              </p>
            </div>
          )}

          {decision === "unauthorized" && !name && (
            <p className="text-white/60 text-sm">Not found in the lifter registry.</p>
          )}

          {(decision === "zone_violation" || decision === "review_required") && reason && (
            <p className="text-white/50 text-xs px-2">{reason}</p>
          )}

          {confPct > 0 && (
            <div className="inline-flex items-center gap-1.5 mt-1 px-2.5 py-1 rounded-full bg-white/10 border border-white/10">
              <span className="text-white/70 text-xs font-mono">{confPct}% read confidence</span>
            </div>
          )}
        </div>
      </div>

      <div
        className="flex items-center justify-center gap-2.5 sm:gap-3 px-4 sm:px-6 py-3.5 sm:py-4 shrink-0"
        style={{ background: cfg.accent }}
      >
        <Icon size={24} strokeWidth={2.5} className="text-white shrink-0 sm:w-8 sm:h-8" />
        <div className="text-center leading-none min-w-0">
          <p className="font-black text-white uppercase text-lg sm:text-2xl md:text-[1.65rem] tracking-[0.08em] sm:tracking-[0.1em]">
            {cfg.label}
          </p>
          <p className="text-white/85 text-xs font-medium mt-1.5 tracking-wide">
            {cfg.sub}
          </p>
        </div>
      </div>
    </div>
  );
}
