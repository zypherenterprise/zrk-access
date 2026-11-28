"use client";

import { ZrkLoader } from "@/components/ui/zrk-loader";
import { useCallback, useEffect, useState } from "react";
import { RefreshCw, ScanFace, Flame, Volume2, DoorOpen } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardHeader, CardTitle, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { DetectionModeToggle } from "@/components/DetectionModeToggle";
import { API_BASE as API } from "@/lib/api";

interface ModeStatus {
  mode: "face" | "fire" | "off";
  by_mode: Record<string, number>;
  fire_ready: boolean;
  fire_enabled: boolean;
  fire_weights: string | null;
  updated_at: string | null;
}

export function DetectionSection() {
  const [status, setStatus] = useState<ModeStatus | null>(null);
  const [nonce, setNonce] = useState(0);

  const load = useCallback(async () => {
    try {
      const r = await fetch(`${API}/api/mode`, { credentials: "include" });
      if (r.ok) setStatus(await r.json());
    } catch {}
  }, []);

  useEffect(() => { load(); }, [load, nonce]);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-foreground">Detection Mode</h2>
          <p className="text-sm text-muted mt-0.5">
            Each camera now runs its own mode, face recognition, fire &amp; smoke, or off , 
            configured on the camera itself so a camera that doesn&apos;t need a pipeline
            doesn&apos;t pay for one.
          </p>
        </div>
        <Button variant="outline" size="sm" onClick={() => setNonce((n) => n + 1)} className="gap-1.5">
          <RefreshCw size={13} /> Refresh
        </Button>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Cameras by Mode</CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <DetectionModeToggle key={nonce} />

          <div className="border-t border-border pt-3 space-y-3 text-sm">
            <div className="flex items-start gap-2.5">
              <ScanFace size={15} className="mt-0.5 shrink-0 text-muted" />
              <div>
                <p className="font-medium text-foreground">Face Recognition</p>
                <p className="text-xs text-muted mt-0.5">
                  Detects and identifies enrolled employees, checks zone clearance, and
                  drives the door relay. Access logs record authorized, zone-violation
                  and unknown-person events.
                </p>
              </div>
            </div>

            <div className="flex items-start gap-2.5">
              <Flame size={15} className="mt-0.5 shrink-0 text-muted" />
              <div>
                <p className="font-medium text-foreground">Fire &amp; Smoke</p>
                <p className="text-xs text-muted mt-0.5">
                  Detects fire and smoke, writing to the same access log (Fire / Smoke
                  tabs), the same alerts, and the same event clips. A detection must
                  persist across several frames before it raises an event, which
                  suppresses false alarms from glare, steam and hi-vis clothing.
                </p>
                <p className="text-xs text-warning mt-1.5">
                  The door relay is never driven by a camera in this mode. Switching a
                  camera away from face recognition while it holds the door open
                  releases its vote, the door locks once no other camera is holding it.
                </p>
              </div>
            </div>
          </div>

          {status?.updated_at && (
            <p className="text-[11px] text-muted border-t border-border pt-3">
              Last changed {new Date(status.updated_at + "Z").toLocaleString()}
            </p>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Fire Model</CardTitle>
        </CardHeader>
        <CardContent className="space-y-2 text-sm">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div>
              <p className="text-[10px] font-semibold text-muted uppercase tracking-wide">Enabled</p>
              <p className="font-mono text-foreground mt-0.5">
                {status ? (status.fire_enabled ? "yes" : "no (VISION_ENABLE_FIRE=0)") : "-"}
              </p>
            </div>
            <div>
              <p className="text-[10px] font-semibold text-muted uppercase tracking-wide">Weights</p>
              <p className="font-mono text-foreground mt-0.5 text-xs break-all">
                {status?.fire_weights || "not found"}
              </p>
            </div>
          </div>
          <p className="text-xs text-muted pt-1">
            Fire detection is enabled by default, the toggle above is the only switch
            you need. The model is loaded on the first switch into fire mode, so face-only
            deployments pay nothing for it. Weights live at{" "}
            <code className="font-mono">models/fire/fire_smoke.onnx</code> (a raw{" "}
            <code className="font-mono">.pt</code> checkpoint also works for testing); set{" "}
            <code className="font-mono">VISION_ENABLE_FIRE=0</code> to hard-disable.
          </p>
        </CardContent>
      </Card>

      <WelcomeAnnounceCard />
      <ShutterAlertCard />
    </div>
  );
}

function WelcomeAnnounceCard() {
  const [enabled, setEnabled] = useState(false);
  const [hostCanSpeak, setHostCanSpeak] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [testing, setTesting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);

  const apply = (d: { enabled?: boolean; host_can_speak?: boolean }) => {
    setEnabled(Boolean(d.enabled));
    setHostCanSpeak(Boolean(d.host_can_speak));
  };

  const load = useCallback(async () => {
    try {
      const r = await fetch(`${API}/api/welcome`, { credentials: "include" });
      if (r.ok) {
        apply(await r.json());
        setError(null);
      }
    } catch {
      setError("Cannot reach backend.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  async function toggle(next: boolean) {
    if (busy) return;
    setBusy(true);
    setError(null);
    setNote(null);
    try {
      const r = await fetch(`${API}/api/welcome`, {
        method: "PUT",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: next }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) {
        setError(typeof d.detail === "string" ? d.detail : "Could not save.");
        return;
      }
      apply(d);
    } catch {
      setError("Cannot reach backend.");
    } finally {
      setBusy(false);
    }
  }

  async function testVoice() {
    if (testing) return;
    setTesting(true);
    setError(null);
    setNote(null);
    try {
      const r = await fetch(`${API}/api/welcome/test`, {
        method: "POST",
        credentials: "include",
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) {
        setError(typeof d.detail === "string" ? d.detail : "Could not play a test.");
        return;
      }
      setNote("Playing a sample on this computer's speakers.");
    } catch {
      setError("Cannot reach backend.");
    } finally {
      setTesting(false);
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Welcome announcement</CardTitle>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="flex items-start justify-between gap-4">
          <div className="min-w-0">
            <p className="text-sm font-medium text-foreground flex items-center gap-1.5">
              <Volume2 size={14} className="text-muted" />
              {loading ? "…" : enabled ? "On" : "Off"}
            </p>
            <p className="text-xs text-muted mt-1">
              When an enrolled person is authorized, this computer says
              &ldquo;Welcome&rdquo; and their name. Turn the switch on, then
              use Test voice. Off by default.
            </p>
          </div>
          <button
            type="button"
            role="switch"
            aria-checked={enabled}
            aria-label="Enable welcome announcement"
            disabled={busy || loading}
            onClick={() => toggle(!enabled)}
            className={`relative shrink-0 h-6 w-11 rounded-full transition-colors disabled:opacity-40 disabled:cursor-not-allowed ${
              enabled ? "bg-success" : "bg-border"
            }`}
          >
            <span
              className={`absolute top-0.5 left-0.5 h-5 w-5 rounded-full bg-white shadow transition-transform ${
                enabled ? "translate-x-5" : ""
              }`}
            />
          </button>
        </div>
        <Button
          variant="outline"
          size="sm"
          className="gap-1.5"
          disabled={!enabled || testing || loading || !hostCanSpeak}
          onClick={testVoice}
        >
          <Volume2 size={13} />
          {testing ? "Playing…" : "Test voice"}
        </Button>
        {error && <p className="text-xs text-destructive">{error}</p>}
        {note && <p className="text-xs text-muted">{note}</p>}
      </CardContent>
    </Card>
  );
}


/* ── Shutter alert timing ──────────────────────────────────────────────────
 *
 * The SITE DEFAULT only; each shutter can override it, and the region itself is
 * drawn on its camera's card (Cameras > Shutters) because that needs a live
 * view of that specific camera.
 *
 * There is deliberately no on/off switch here. Shutter monitoring is always on
 * and CONFIGURING A SHUTTER IS WHAT ENABLES IT, a master switch on top of that
 * would be a second, silent way for the feature to be off, so an operator who
 * had calibrated a shutter and saw nothing happen would have two places to look
 * instead of one. See docs/shutter-monitoring.md.
 */
function ShutterAlertCard() {
  const [openSecs, setOpenSecs] = useState("300");
  const [unclearSecs, setUnclearSecs] = useState("600");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");

  useEffect(() => {
    (async () => {
      try {
        const r = await fetch(`${API}/api/shutters/settings`, { credentials: "include" });
        if (r.ok) {
          const d = await r.json();
          setOpenSecs(String(d.open_alert_secs ?? 300));
          setUnclearSecs(String(d.unclear_alert_secs ?? 600));
        }
      } catch {} finally { setLoading(false); }
    })();
  }, []);

  async function save() {
    setBusy(true); setNote("");
    try {
      const r = await fetch(`${API}/api/shutters/settings`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify({
          open_alert_secs: Number(openSecs) || 300,
          unclear_alert_secs: Number(unclearSecs) || 600,
        }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || "Could not save");
      setOpenSecs(String(d.open_alert_secs));
      setUnclearSecs(String(d.unclear_alert_secs));
      setNote("Saved.");
    } catch (e) {
      setNote(e instanceof Error ? e.message : "Could not save");
    } finally { setBusy(false); }
  }

  const mins = (Number(openSecs) || 0) / 60;

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <DoorOpen size={15} className="text-muted" /> Container shutters
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-4">
        <p className="text-sm text-muted">
          Shutters are watched continuously, alongside whichever detection mode is
          selected above, this is not a mode, and it never affects the door. Define
          the region for each one on its camera in{" "}
          <strong>Cameras &rsaquo; Shutters</strong>.
        </p>

        <div className="flex flex-wrap items-end gap-4">
          <div>
            <label className="text-xs font-medium text-foreground block mb-1">
              Alert when a shutter stays open for
            </label>
            <div className="flex items-center gap-2">
              <Input
                type="number" min={10} value={openSecs} disabled={loading}
                onChange={(e) => setOpenSecs(e.target.value)}
                className="h-9 w-28"
              />
              <span className="text-xs text-muted">
                seconds{mins >= 1 ? ` (${mins % 1 === 0 ? mins : mins.toFixed(1)} min)` : ""}
              </span>
            </div>
          </div>

          <div>
            <label className="text-xs font-medium text-foreground block mb-1">
              Report an unreadable view after
            </label>
            <div className="flex items-center gap-2">
              <Input
                type="number" min={30} value={unclearSecs} disabled={loading}
                onChange={(e) => setUnclearSecs(e.target.value)}
                className="h-9 w-28"
              />
              <span className="text-xs text-muted">seconds</span>
            </div>
          </div>

          <Button size="sm" onClick={save} disabled={busy || loading} className="gap-1.5 h-9">
            {busy ? <ZrkLoader size={13} /> : null}
            Save
          </Button>
        </div>

        <p className="text-xs text-muted">
          While a shutter stays open the alert repeats on the same interval, so an
          ignored one keeps asking. The second timer covers a shutter that cannot be
          read at all, camera knocked out of alignment, a vehicle parked across the
          view, or the camera offline, which would otherwise leave it silently
          unmonitored.
        </p>
        {note && <p className="text-xs text-muted">{note}</p>}
      </CardContent>
    </Card>
  );
}
