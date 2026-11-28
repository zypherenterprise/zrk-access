"use client";

/**
 * IdentityCard, premium kiosk overlay shown over live video.
 *
 * Large, portrait ID-card with dark glassmorphism (translucent dark bg +
 * backdrop-blur) so white text stays legible over any video background.
 * Status colour expresses via a top accent bar + left border + coloured glow
 * + a bold solid status bar. The photo sits in a solid (non-blurred) frame.
 */

import { ShieldCheck, ShieldX, UserX, X } from "lucide-react";

/* ── Types ──────────────────────────────────────────────────────────────── */

export type AccessState = "authorized" | "unauthorized" | "missing";

export interface IdentityCardProps {
  state:            AccessState;
  name:             string;
  cameraZone:       string;
  photoUrl?:        string | null;
  confidence?:      number;
  captureScore?:    number;
  authorizedZones?: string[];
  employeeCode?:    string | null;
  entryTime?:       string | null;
  method?:          string | null;
  onDismiss?:       () => void;
}

/* ── Per-state palette ───────────────────────────────────────────────────── */

const CFG: Record<AccessState, {
  accent:   string;
  glow:     string;
  label:    string;
  sub:      string;
  Icon:     React.ElementType;
}> = {
  authorized: {
    accent: "#059669",
    glow:   "rgba(5, 150, 105, 0.50)",
    label:  "AUTHORIZED",
    sub:    "Access granted",
    Icon:   ShieldCheck,
  },
  unauthorized: {
    accent: "#D97706",
    glow:   "rgba(217, 119, 6, 0.50)",
    label:  "ZONE VIOLATION",
    sub:    "Not cleared for this zone",
    Icon:   ShieldX,
  },
  missing: {
    accent: "#DC2626",
    glow:   "rgba(220, 38, 38, 0.50)",
    label:  "UNREGISTERED",
    sub:    "Person not in system",
    Icon:   UserX,
  },
};

/* ── Component ──────────────────────────────────────────────────────────── */

export default function IdentityCard({
  state,
  name,
  cameraZone,
  photoUrl,
  confidence,
  captureScore,
  authorizedZones = [],
  employeeCode,
  entryTime,
  method,
  onDismiss,
}: IdentityCardProps) {
  const cfg  = CFG[state];
  const Icon = cfg.Icon;
  const qualityPct = state === "missing"
    ? Math.round((captureScore ?? 0) * 100)
    : Math.round((confidence ?? 0) * 100);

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
      {/* Top accent bar */}
      <div style={{ height: "6px", background: cfg.accent }} />

      {/* Header row */}
      <div className="flex items-center justify-between px-4 sm:px-7 pt-3.5 sm:pt-4 shrink-0">
        <span className="flex items-center gap-2 text-white/50 text-[10px] sm:text-[12px] font-semibold uppercase tracking-[0.15em] sm:tracking-[0.2em]">
          <span className="dot-live" style={{ background: cfg.accent }} />
          Live Identity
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

      {/* Body */}
      <div className="px-4 sm:px-7 pt-3.5 sm:pt-5 pb-4 sm:pb-5 flex flex-col items-center gap-3.5 sm:gap-4 flex-1 min-h-0 overflow-y-auto">
        {/* Photo, solid frame, NOT blurred */}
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
              alt={name}
              className="w-full h-full object-cover"
              style={{ backdropFilter: "none" }}
            />
          ) : (
            <div className="w-full h-full flex items-center justify-center">
              <UserX size={48} strokeWidth={1} className="text-white/40 sm:w-14 sm:h-14" />
            </div>
          )}
        </div>

        {/* Text */}
        <div className="w-full text-center space-y-2 sm:space-y-2.5">
          <p className="text-white font-bold leading-tight truncate px-2 text-xl sm:text-[1.65rem] md:text-[1.85rem]">
            {name}
          </p>
          {(employeeCode || method || entryTime) && (
            <div className="space-y-0.5">
              {employeeCode && (
                <p className="text-white/70 text-sm font-mono">{employeeCode}</p>
              )}
              {entryTime && (
                <p className="text-white/55 text-xs">{entryTime}</p>
              )}
              {method && (
                <p className="text-white/55 text-[11px] uppercase tracking-[0.14em] font-semibold">{method}</p>
              )}
            </div>
          )}

          {state === "authorized" && (
            <div>
              <p className="text-white/45 text-[11px] uppercase tracking-[0.18em] font-semibold mb-1">
                Cleared for
              </p>
              <p className="text-white/90 text-base font-medium">{cameraZone || "-"}</p>
            </div>
          )}

          {state === "unauthorized" && (
            <div className="space-y-2">
              <div>
                <p className="text-white/45 text-[11px] uppercase tracking-[0.18em] font-semibold mb-1">
                  Attempted zone
                </p>
                <p className="text-white/90 text-base font-medium">{cameraZone || "-"}</p>
              </div>
              {authorizedZones.length > 0 && (
                <div>
                  <p className="text-white/35 text-[11px] uppercase tracking-[0.18em] font-semibold mb-1">
                    Authorised for
                  </p>
                  <p className="text-white/65 text-sm">{authorizedZones.join(", ")}</p>
                </div>
              )}
            </div>
          )}

          {state === "missing" && (
            <div>
              <p className="text-white/45 text-[11px] uppercase tracking-[0.18em] font-semibold mb-1">
                Detected at
              </p>
              <p className="text-white/90 text-base font-medium">{cameraZone || "-"}</p>
            </div>
          )}

          {qualityPct > 0 && (
            <div className="inline-flex items-center gap-1.5 mt-1 px-2.5 py-1 rounded-full bg-white/10 border border-white/10">
              <span className="text-white/70 text-xs font-mono">
                {state === "missing"
                  ? `${qualityPct}% capture quality`
                  : `${qualityPct}% match`}
              </span>
            </div>
          )}
        </div>
      </div>

      {/* Status bar, solid colour, always high-contrast */}
      <div
        className="flex items-center justify-center gap-2.5 sm:gap-3 px-4 sm:px-6 py-3.5 sm:py-4 shrink-0"
        style={{ background: cfg.accent }}
      >
        <Icon size={24} strokeWidth={2.5} className="text-white shrink-0 sm:w-8 sm:h-8" />
        <div className="text-center leading-none min-w-0">
          <p
            className="font-black text-white uppercase text-lg sm:text-2xl md:text-[1.65rem] tracking-[0.08em] sm:tracking-[0.1em]"
          >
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
