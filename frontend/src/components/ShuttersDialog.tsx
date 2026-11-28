"use client";

import { ZrkLoader } from "@/components/ui/zrk-loader";
/**
 * Shutters for one camera, define the region, calibrate it, watch it decide.
 *
 * Calibration IS the model (see docs/shutter-monitoring.md): the operator drags
 * four corners over the shutter, captures it once open and once closed, and
 * that is everything the classifier ever gets. No training, no dataset.
 *
 * Two things here are deliberate rather than decorative:
 *
 *  - The corners are dragged on a LIVE frame, and stored NORMALIZED to 0..1.
 *    The preview is a downscaled stream JPEG, so pixel coordinates would be
 *    wrong the moment STREAM_MAX_WIDTH or the capture resolution changed.
 *    Normalized means this component never needs to know the true frame size.
 *
 *  - The raw distances behind each verdict are shown, not hidden. This system
 *    has no test suite and CLAUDE.md is explicit that detection changes are
 *    verified by watching a real camera; an operator asked to trust an
 *    automatic door-shutter alert should be able to see the numbers it turns on
 *    before it starts raising alarms at 3am.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import {
  X, Plus, Trash2, Camera, DoorOpen, DoorClosed, AlertTriangle,
  CheckCircle2, HelpCircle, RefreshCw, Save,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { API_BASE } from "@/lib/api";
import { LIVE_FETCH } from "@/lib/live-fetch";

/* ── Types ─────────────────────────────────────────────────────────────── */

type Pt = [number, number];

interface ShutterRefs {
  open: number;
  closed: number;
  calibrated: boolean;
  items: { stem: string; label: string }[];
}

interface Verdict {
  state: "open" | "closed" | "unclear";
  d_open: number | null;
  d_closed: number | null;
  margin: number;
  edge_h_ratio?: number;
  periodicity?: number;
  contrast?: number;
}

export interface Shutter {
  id: number;
  camera_id: number;
  name: string;
  quad: Pt[];
  enabled: boolean;
  open_threshold_secs: number;
  effective_threshold_secs: number;
  state: string;
  state_since: string;
  references: ShutterRefs;
  live?: { observed?: Verdict | null; held_secs?: number; unclear_secs?: number };
}

interface Props {
  open: boolean;
  onClose: () => void;
  cameraId: number;
  cameraName: string;
  deviceId: string;
}

/** A sensible starting region: the middle of the frame, as a rectangle the
 *  operator then drags into the shutter's real perspective. */
const DEFAULT_QUAD: Pt[] = [[0.3, 0.3], [0.7, 0.3], [0.7, 0.75], [0.3, 0.75]];

const STATE_STYLE: Record<string, { label: string; cls: string; Icon: React.ElementType }> = {
  open:    { label: "Open",    cls: "text-warning bg-warning/10 border-warning/30",           Icon: DoorOpen },
  closed:  { label: "Closed",  cls: "text-success bg-success/10 border-success/30",           Icon: DoorClosed },
  unclear: { label: "Unclear", cls: "text-muted bg-muted/10 border-border",                   Icon: HelpCircle },
  unknown: { label: "Not yet read", cls: "text-muted bg-muted/10 border-border",              Icon: HelpCircle },
};

function fmtDuration(secs: number): string {
  const s = Math.max(0, Math.round(secs));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}

/* ── Region editor ─────────────────────────────────────────────────────── */

function QuadEditor({
  deviceId, quad, onChange,
}: { deviceId: string; quad: Pt[]; onChange: (q: Pt[]) => void }) {
  const boxRef = useRef<HTMLDivElement>(null);
  const [dragging, setDragging] = useState<number | null>(null);
  const [frameSrc, setFrameSrc] = useState("");
  const [failed, setFailed] = useState(false);

  // Refresh the still every 2s. Deliberately NOT the chained-fetch live view
  // (LiveFeed): dragging a corner against a 10fps video is fighting a moving
  // target, and the shutter is not going anywhere while it is being framed.
  useEffect(() => {
    let alive = true;
    const tick = () => {
      if (!alive) return;
      setFrameSrc(`${API_BASE}/video/frame/${deviceId}?t=${Date.now()}`);
    };
    tick();
    const id = setInterval(tick, 2000);
    return () => { alive = false; clearInterval(id); };
  }, [deviceId]);

  const pointFromEvent = useCallback((clientX: number, clientY: number): Pt => {
    const box = boxRef.current;
    if (!box) return [0, 0];
    const r = box.getBoundingClientRect();
    // Normalized to the RENDERED box, which is why this never needs to know the
    // camera's real resolution.
    return [
      Math.min(1, Math.max(0, (clientX - r.left) / Math.max(1, r.width))),
      Math.min(1, Math.max(0, (clientY - r.top) / Math.max(1, r.height))),
    ];
  }, []);

  useEffect(() => {
    if (dragging === null) return;
    const move = (e: PointerEvent) => {
      const p = pointFromEvent(e.clientX, e.clientY);
      const next = quad.slice() as Pt[];
      next[dragging] = p;
      onChange(next);
    };
    const up = () => setDragging(null);
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
    return () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
    };
  }, [dragging, quad, onChange, pointFromEvent]);

  const poly = quad.map(([x, y]) => `${x * 100},${y * 100}`).join(" ");

  return (
    <div
      ref={boxRef}
      className="relative w-full aspect-video bg-black rounded-md overflow-hidden select-none touch-none"
    >
      {frameSrc && !failed && (
        // eslint-disable-next-line @next/next/no-img-element
        <img
          src={frameSrc}
          alt="Camera view"
          className="absolute inset-0 w-full h-full object-contain"
          onError={() => setFailed(true)}
          onLoad={() => setFailed(false)}
          draggable={false}
        />
      )}
      {failed && (
        <div className="absolute inset-0 grid place-items-center text-xs text-muted px-4 text-center">
          This camera is not producing frames yet. The region can still be drawn,
          but calibration needs a live view.
        </div>
      )}

      <svg viewBox="0 0 100 100" preserveAspectRatio="none" className="absolute inset-0 w-full h-full">
        <polygon
          points={poly}
          fill="rgba(56,189,248,0.16)"
          stroke="rgb(56,189,248)"
          strokeWidth={0.5}
          vectorEffect="non-scaling-stroke"
        />
      </svg>

      {quad.map(([x, y], i) => (
        <button
          key={i}
          onPointerDown={(e) => { e.preventDefault(); setDragging(i); }}
          className="absolute w-5 h-5 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-white
                     bg-sky-400 shadow cursor-grab active:cursor-grabbing touch-none"
          style={{ left: `${x * 100}%`, top: `${y * 100}%` }}
          aria-label={`Corner ${i + 1}`}
        />
      ))}
    </div>
  );
}

/* ── One shutter ───────────────────────────────────────────────────────── */

function ShutterEditor({
  shutter, deviceId, onSaved, onDeleted,
}: {
  shutter: Shutter;
  deviceId: string;
  onSaved: () => void;
  onDeleted: () => void;
}) {
  const [name, setName] = useState(shutter.name);
  const [quad, setQuad] = useState<Pt[]>(
    shutter.quad?.length === 4 ? shutter.quad : DEFAULT_QUAD,
  );
  const [threshold, setThreshold] = useState(String(shutter.open_threshold_secs || ""));
  const [busy, setBusy] = useState<string>("");
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [preview, setPreview] = useState<{ crop: string; verdict: Verdict } | null>(null);
  const [refs, setRefs] = useState<ShutterRefs>(shutter.references);

  const dirty =
    name !== shutter.name ||
    JSON.stringify(quad) !== JSON.stringify(shutter.quad) ||
    (Number(threshold) || 0) !== shutter.open_threshold_secs;

  async function save() {
    setBusy("save"); setMsg(null);
    try {
      const r = await fetch(`${API_BASE}/api/shutters/${shutter.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify({
          name,
          quad,
          open_threshold_secs: Number(threshold) || 0,
        }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || "Could not save");
      setMsg({ ok: true, text: "Saved. The region was changed, so calibration references are re-read." });
      onSaved();
    } catch (e) {
      setMsg({ ok: false, text: e instanceof Error ? e.message : "Could not save" });
    } finally { setBusy(""); }
  }

  const refresh = useCallback(async () => {
    setBusy("preview"); setMsg(null);
    try {
      const r = await fetch(`${API_BASE}/api/shutters/${shutter.id}/preview`, LIVE_FETCH);
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || "Preview unavailable");
      setPreview({ crop: d.crop, verdict: d.verdict });
      setRefs(d.references);
    } catch (e) {
      setPreview(null);
      setMsg({ ok: false, text: e instanceof Error ? e.message : "Preview unavailable" });
    } finally { setBusy(""); }
  }, [shutter.id]);

  async function capture(label: "open" | "closed") {
    setBusy(label); setMsg(null);
    try {
      const form = new FormData();
      form.append("label", label);
      const r = await fetch(`${API_BASE}/api/shutters/${shutter.id}/reference`, {
        method: "POST", credentials: "include", body: form,
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || "Capture failed");
      setRefs(d.references);
      setMsg({ ok: true, text: `Captured a "${label}" reference.` });
      refresh();
    } catch (e) {
      setMsg({ ok: false, text: e instanceof Error ? e.message : "Capture failed" });
    } finally { setBusy(""); }
  }

  async function dropRef(stem: string) {
    try {
      const r = await fetch(`${API_BASE}/api/shutters/${shutter.id}/reference/${stem}`, {
        method: "DELETE", credentials: "include",
      });
      const d = await r.json().catch(() => ({}));
      if (r.ok) setRefs(d.references);
    } catch {}
  }

  async function remove() {
    setBusy("delete");
    try {
      await fetch(`${API_BASE}/api/shutters/${shutter.id}`, {
        method: "DELETE", credentials: "include",
      });
      onDeleted();
    } finally { setBusy(""); }
  }

  const st = STATE_STYLE[shutter.state] ?? STATE_STYLE.unknown;
  const heldSecs = shutter.live?.held_secs ?? 0;

  return (
    <div className="border border-border rounded-lg p-3 space-y-3 bg-card">
      {/* Header: name + current state */}
      <div className="flex items-start gap-2 flex-wrap">
        <Input
          value={name}
          onChange={(e) => setName(e.target.value)}
          className="flex-1 min-w-[10rem] h-8 text-sm"
          placeholder="Container / bay name"
        />
        <span className={`inline-flex items-center gap-1.5 px-2 py-1 rounded-md border text-xs font-medium ${st.cls}`}>
          <st.Icon size={13} strokeWidth={1.5} />
          {st.label}
          {shutter.state === "open" && heldSecs > 0 && ` · ${fmtDuration(heldSecs)}`}
        </span>
        <button
          onClick={remove}
          disabled={busy === "delete"}
          className="p-1.5 rounded-md text-muted hover:text-destructive hover:bg-destructive/10"
          title="Remove this shutter"
        >
          <Trash2 size={14} strokeWidth={1.5} />
        </button>
      </div>

      {!refs.calibrated && (
        <p className="flex items-start gap-1.5 text-xs text-warning bg-warning/10 border border-warning/25 rounded-md px-2 py-1.5">
          <AlertTriangle size={13} strokeWidth={1.5} className="mt-px shrink-0" />
          <span>
            Not calibrated yet. Capture the shutter once <strong>closed</strong> and once{" "}
            <strong>open</strong>, until both exist this shutter is never reported as either,
            so it will not raise alerts.
          </span>
        </p>
      )}

      <div className="grid gap-3 lg:grid-cols-2">
        <div className="space-y-2">
          <p className="text-[11px] uppercase tracking-wide font-semibold text-muted">
            Region, drag the four corners onto the shutter
          </p>
          <QuadEditor deviceId={deviceId} quad={quad} onChange={setQuad} />
          <p className="text-[11px] text-muted">
            Follow the shutter&apos;s real shape, corners included. Anything inside this
            outline that is not the shutter, ground, sky, a neighbouring container, is
            scenery that changes through the day and will make the reading drift.
          </p>
        </div>

        <div className="space-y-2">
          <div className="flex items-center justify-between">
            <p className="text-[11px] uppercase tracking-wide font-semibold text-muted">
              What the system sees
            </p>
            <Button variant="outline" size="sm" onClick={refresh}
                    disabled={busy === "preview"} className="h-7 gap-1 text-xs">
              {busy === "preview"
                ? <ZrkLoader size={12} />
                : <RefreshCw size={12} />}
              Check
            </Button>
          </div>

          <div className="rounded-md border border-border bg-accent/40 p-2 min-h-[7rem]">
            {preview ? (
              <div className="flex gap-3">
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img src={preview.crop} alt="Region" className="w-24 h-24 rounded object-cover border border-border" />
                <div className="text-xs space-y-1 min-w-0">
                  <p className="font-medium text-foreground">
                    Reads as{" "}
                    <span className={
                      preview.verdict.state === "open" ? "text-warning"
                      : preview.verdict.state === "closed" ? "text-success" : "text-muted"
                    }>
                      {preview.verdict.state}
                    </span>
                  </p>
                  {/* The numbers, deliberately visible. Lower distance = better
                      match; the decision needs a clear gap between the two. */}
                  <p className="font-mono text-[11px] text-muted">
                    closed {preview.verdict.d_closed?.toFixed(3) ?? "-"} ·
                    {" "}open {preview.verdict.d_open?.toFixed(3) ?? "-"}
                  </p>
                  <p className="font-mono text-[11px] text-muted">
                    gap {preview.verdict.margin.toFixed(3)}
                  </p>
                  {preview.verdict.state === "unclear" && (
                    <p className="text-[11px] text-muted">
                      Too close to call, or the view matches neither reference. The
                      shutter keeps its last known state.
                    </p>
                  )}
                </div>
              </div>
            ) : (
              <p className="text-xs text-muted">
                Press <strong>Check</strong> to see the cropped region and the numbers
                behind its verdict.
              </p>
            )}
          </div>

          <div className="flex gap-2">
            <Button variant="outline" size="sm" onClick={() => capture("closed")}
                    disabled={!!busy} className="flex-1 gap-1.5 text-xs h-8">
              {busy === "closed" ? <ZrkLoader size={13} /> : <DoorClosed size={13} />}
              Capture closed ({refs.closed})
            </Button>
            <Button variant="outline" size="sm" onClick={() => capture("open")}
                    disabled={!!busy} className="flex-1 gap-1.5 text-xs h-8">
              {busy === "open" ? <ZrkLoader size={13} /> : <DoorOpen size={13} />}
              Capture open ({refs.open})
            </Button>
          </div>
          <p className="text-[11px] text-muted">
            If it ever reads wrong, capture another reference with the correct label
            rather than changing a setting. Adding shots at dusk and at night is how it
            learns your lighting.
          </p>

          {refs.items.length > 0 && (
            <div className="flex flex-wrap gap-1">
              {refs.items.map((it) => (
                <span key={it.stem}
                      className="inline-flex items-center gap-1 text-[11px] px-1.5 py-0.5 rounded border border-border bg-card">
                  {it.label === "open"
                    ? <DoorOpen size={10} className="text-warning" />
                    : <DoorClosed size={10} className="text-success" />}
                  {it.label}
                  <button onClick={() => dropRef(it.stem)}
                          className="text-muted hover:text-destructive" title="Remove">
                    <X size={10} />
                  </button>
                </span>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* Per-shutter override */}
      <div className="flex items-end gap-2 flex-wrap pt-1 border-t border-border">
        <div>
          <label className="text-[11px] uppercase tracking-wide font-semibold text-muted block mb-1">
            Alert after (seconds)
          </label>
          <Input
            type="number" min={0} value={threshold}
            onChange={(e) => setThreshold(e.target.value)}
            placeholder={String(shutter.effective_threshold_secs)}
            className="h-8 w-32 text-sm"
          />
        </div>
        <p className="text-[11px] text-muted flex-1 min-w-[12rem] pb-1.5">
          Leave blank to use the site default
          ({fmtDuration(shutter.effective_threshold_secs)}), set in Settings ▸ Detection.
        </p>
        <Button size="sm" onClick={save} disabled={!dirty || !!busy} className="h-8 gap-1.5 text-xs">
          {busy === "save" ? <ZrkLoader size={13} /> : <Save size={13} />}
          Save
        </Button>
      </div>

      {msg && (
        <p className={`text-xs flex items-start gap-1.5 ${msg.ok ? "text-success" : "text-destructive"}`}>
          {msg.ok ? <CheckCircle2 size={13} className="mt-px shrink-0" />
                  : <AlertTriangle size={13} className="mt-px shrink-0" />}
          {msg.text}
        </p>
      )}
    </div>
  );
}

/* ── Dialog ────────────────────────────────────────────────────────────── */

export function ShuttersDialog({ open, onClose, cameraId, cameraName, deviceId }: Props) {
  const [shutters, setShutters] = useState<Shutter[]>([]);
  const [loading, setLoading] = useState(true);
  const [adding, setAdding] = useState(false);

  const load = useCallback(async () => {
    try {
      const r = await fetch(`${API_BASE}/api/shutters?camera_id=${cameraId}`, LIVE_FETCH);
      if (r.ok) {
        const d = await r.json();
        setShutters(d.shutters ?? []);
      }
    } catch {} finally { setLoading(false); }
  }, [cameraId]);

  useEffect(() => {
    if (!open) return;
    setLoading(true);
    load();
    // State only changes on the monitor's ~1 Hz tick and a confirmed transition
    // takes several seconds, so 5s is plenty, this dialog is a setup screen,
    // not a live view.
    const id = setInterval(load, 5000);
    return () => clearInterval(id);
  }, [open, load]);

  async function add() {
    setAdding(true);
    try {
      await fetch(`${API_BASE}/api/shutters`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "include",
        body: JSON.stringify({
          camera_id: cameraId,
          name: `Shutter ${shutters.length + 1}`,
          quad: DEFAULT_QUAD,
        }),
      });
      await load();
    } finally { setAdding(false); }
  }

  if (!open) return null;

  return (
    <div className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm grid place-items-center p-4"
         onClick={onClose}>
      <div className="bg-background border border-border rounded-xl w-full max-w-4xl max-h-[90vh] overflow-y-auto"
           onClick={(e) => e.stopPropagation()}>
        <div className="sticky top-0 bg-background border-b border-border px-4 py-3 flex items-center justify-between gap-3">
          <div>
            <h2 className="text-base font-semibold text-foreground">Shutters: {cameraName}</h2>
            <p className="text-xs text-muted mt-0.5">
              Watched continuously, in both detection modes. Alerts fire when one stays
              open past its time limit.
            </p>
          </div>
          <button onClick={onClose} className="p-1.5 rounded-md text-muted hover:bg-accent">
            <X size={16} />
          </button>
        </div>

        <div className="p-4 space-y-3">
          {loading ? (
            <p className="text-sm text-muted flex items-center gap-2">
              <ZrkLoader size={14} /> Loading…
            </p>
          ) : shutters.length === 0 ? (
            <div className="text-center py-8 space-y-2">
              <Camera size={28} strokeWidth={1.2} className="mx-auto text-muted" />
              <p className="text-sm text-muted">
                No shutters defined for this camera yet.
              </p>
            </div>
          ) : (
            shutters.map((s) => (
              <ShutterEditor
                key={s.id}
                shutter={s}
                deviceId={deviceId}
                onSaved={load}
                onDeleted={load}
              />
            ))
          )}

          <Button variant="outline" onClick={add} disabled={adding} className="w-full gap-1.5">
            {adding ? <ZrkLoader size={14} /> : <Plus size={14} />}
            Add a shutter to this camera
          </Button>
        </div>
      </div>
    </div>
  );
}
