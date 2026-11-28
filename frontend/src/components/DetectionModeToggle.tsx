"use client";

/**
 * Detection-mode summary + bulk override.
 *
 * Detection mode moved to a per-camera setting (Cameras ▸ Edit ▸ Detection , 
 * see frontend/src/app/(dashboard)/cameras/page.tsx), so there is no longer a
 * single "the mode" this control switches. This component instead shows how
 * many cameras are on each mode right now, and offers "apply to every camera
 * at once" as a convenience for a single-camera site or a facility-wide
 * override, it is deliberately a little heavy (confirm-on-click, explicit
 * warning) because it silently overwrites any per-camera customisation.
 */

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { ScanFace, Flame, PowerOff, AlertTriangle, ArrowUpRight } from "lucide-react";
import { ZrkLoader } from "@/components/ui/zrk-loader";
import { Button } from "@/components/ui/button";
import { API_BASE as API } from "@/lib/api";

type Mode = "face" | "fire" | "off";

interface ModeStatus {
  mode: Mode;
  modes: Mode[];
  by_mode: Record<string, number>;
  fire_ready: boolean;
  fire_enabled: boolean;
  fire_weights: string | null;
  updated_at: string | null;
}

const MODE_INFO: Record<Mode, { label: string; blurb: string; Icon: typeof ScanFace }> = {
  face: {
    label: "Face Recognition",
    blurb: "Recognizes enrolled employees and unlocks the door for cleared zones.",
    Icon: ScanFace,
  },
  fire: {
    label: "Fire & Smoke",
    blurb: "Watches for fire and smoke. Raises alerts and records clips, the door is not unlocked.",
    Icon: Flame,
  },
  off: {
    label: "Off",
    blurb: "No detection, live view only.",
    Icon: PowerOff,
  },
};

export function DetectionModeToggle({ compact = false }: { compact?: boolean }) {
  const [status, setStatus] = useState<ModeStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState<Mode | null>(null);
  const [feedback, setFeedback] = useState<{ type: "success" | "error"; msg: string } | null>(null);

  const load = useCallback(async () => {
    try {
      const r = await fetch(`${API}/api/mode`, { credentials: "include" });
      if (r.ok) setStatus(await r.json());
    } catch {
      /* leave previous status visible rather than blanking the control */
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const applyToAll = async (mode: Mode) => {
    if (busy) return;
    if (confirming !== mode) { setConfirming(mode); setTimeout(() => setConfirming(null), 4000); return; }
    setConfirming(null);
    setBusy(true);
    setFeedback(null);
    try {
      const r = await fetch(`${API}/api/mode`, {
        method: "PUT",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode }),
      });
      const d = await r.json();
      if (r.ok) {
        setFeedback({ type: "success", msg: `Every camera (${d.cameras_updated}) switched to ${MODE_INFO[mode].label}.` });
        await load();
      } else {
        setFeedback({ type: "error", msg: d.detail || "Failed to switch mode." });
      }
    } catch {
      setFeedback({ type: "error", msg: "Cannot reach backend." });
    } finally {
      setBusy(false);
      setTimeout(() => setFeedback(null), 6000);
    }
  };

  if (!status) {
    return (
      <div className="flex items-center gap-2 text-xs text-muted">
        <ZrkLoader size={16} /> Loading mode…
      </div>
    );
  }

  return (
    <div className={compact ? "space-y-2" : "space-y-3"}>
      {/* Per-mode camera counts, the accurate picture now that mode is
          per-camera. Zero cameras total means nothing has been added yet. */}
      <div className="flex flex-wrap gap-2">
        {(["face", "fire", "off"] as Mode[]).map((m) => {
          const { label, Icon } = MODE_INFO[m];
          const count = status.by_mode?.[m] ?? 0;
          return (
            <span
              key={m}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md border border-border bg-card text-xs"
            >
              <Icon size={12} strokeWidth={2} className="text-muted" />
              <span className="font-medium text-foreground">{count}</span>
              <span className="text-muted">{label}</span>
            </span>
          );
        })}
      </div>

      <p className="text-[11px] text-muted">
        Shutter, Vehicle / Plate and Lifter detection are configured per camera only , 
        they aren&apos;t part of this bulk face/fire/off switch.
      </p>

      <Link
        href="/cameras"
        className="inline-flex items-center gap-1 text-xs text-primary font-medium hover:underline"
      >
        Configure per camera <ArrowUpRight size={12} />
      </Link>

      {!compact && (
        <div className="border-t border-border pt-3 space-y-2">
          <p className="text-xs font-medium text-foreground">Apply one mode to every camera</p>
          <div className="flex flex-wrap items-center gap-1.5">
            {(["face", "fire", "off"] as Mode[]).map((m) => {
              const { label, Icon } = MODE_INFO[m];
              return (
                <Button
                  key={m}
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={busy}
                  onClick={() => applyToAll(m)}
                  className={`gap-1.5 ${confirming === m ? "border-warning text-warning" : ""}`}
                >
                  <Icon size={13} strokeWidth={2} />
                  {confirming === m ? `Confirm: all → ${label}?` : label}
                </Button>
              );
            })}
          </div>
          <p className="text-xs text-muted">{MODE_INFO[status.mode]?.blurb}</p>
        </div>
      )}

      {/* The single most confusing failure this feature can have: fire mode is
          selected on a camera but no model is loaded, so nothing is ever
          detected and the logs stay silent. Say so explicitly instead of
          looking healthy. */}
      {(status.by_mode?.fire ?? 0) > 0 && !status.fire_ready && (
        <div className="flex items-start gap-2 text-xs text-warning bg-warning/10 border border-warning/25 rounded-md px-2.5 py-2">
          <AlertTriangle size={13} className="mt-0.5 shrink-0" />
          <span>
            {!status.fire_enabled
              ? <>A camera is set to Fire &amp; Smoke, but detection was hard-disabled on the server with <code className="font-mono">VISION_ENABLE_FIRE=0</code>. Nothing will be detected.</>
              : <>A camera is set to Fire &amp; Smoke, but no weights were found at <code className="font-mono">models/fire/fire_smoke.onnx</code>. Nothing will be detected.</>}
          </span>
        </div>
      )}

      {status.fire_ready && (
        <p className="text-[11px] text-muted">
          Fire detection is ready{status.fire_weights ? ` (${status.fire_weights})` : ""}.
        </p>
      )}

      {feedback && (
        <p className={`text-xs ${feedback.type === "success" ? "text-success" : "text-destructive"}`}>
          {feedback.msg}
        </p>
      )}
    </div>
  );
}
