"use client";

import { ZrkLoader } from "@/components/ui/zrk-loader";
/**
 * Detection-area editor, confines face/fire/vehicle detection to one region
 * of a camera's view, the same idea as ShuttersDialog's quad but generalized
 * to an N-point polygon (>=3 points) since a detection area is more often an
 * irregular patch of floor than a shutter's clean rectangle.
 *
 * Points are dragged on a live still and stored NORMALIZED to 0..1, same
 * reasoning as shutters.quad: the preview is a downscaled stream JPEG, so
 * pixel coordinates would drift the moment STREAM_MAX_WIDTH or the capture
 * resolution changed. See core/utils.py::bbox_center_in_roi for how the
 * backend tests a detection box's CENTER against this polygon.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { Plus, Trash2, RotateCcw, Save, Info } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import { API_BASE } from "@/lib/api";

type Pt = [number, number];

/** Whole frame, the natural starting point for an admin narrowing it down. */
const FULL_FRAME: Pt[] = [[0.05, 0.05], [0.95, 0.05], [0.95, 0.95], [0.05, 0.95]];

interface Props {
  open: boolean;
  onClose: () => void;
  cameraId: number;
  deviceId: string;
  initialRoi: Pt[];
  onSaved: (roi: Pt[]) => void;
}

function PolygonEditor({
  deviceId, points, onChange,
}: { deviceId: string; points: Pt[]; onChange: (p: Pt[]) => void }) {
  const boxRef = useRef<HTMLDivElement>(null);
  const [dragging, setDragging] = useState<number | null>(null);
  const [frameSrc, setFrameSrc] = useState("");
  const [failed, setFailed] = useState(false);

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
    return [
      Math.min(1, Math.max(0, (clientX - r.left) / Math.max(1, r.width))),
      Math.min(1, Math.max(0, (clientY - r.top) / Math.max(1, r.height))),
    ];
  }, []);

  useEffect(() => {
    if (dragging === null) return;
    const move = (e: PointerEvent) => {
      const p = pointFromEvent(e.clientX, e.clientY);
      const next = points.slice() as Pt[];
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
  }, [dragging, points, onChange, pointFromEvent]);

  const poly = points.map(([x, y]) => `${x * 100},${y * 100}`).join(" ");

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
          This camera is not producing frames yet. The region can still be drawn.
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

      {points.map(([x, y], i) => (
        <button
          key={i}
          onPointerDown={(e) => { e.preventDefault(); setDragging(i); }}
          className="absolute w-5 h-5 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-white
                     bg-sky-400 shadow cursor-grab active:cursor-grabbing touch-none flex items-center justify-center
                     text-[9px] font-bold text-black"
          style={{ left: `${x * 100}%`, top: `${y * 100}%` }}
          aria-label={`Point ${i + 1}`}
        >
          {i + 1}
        </button>
      ))}
    </div>
  );
}

export function DetectionRoiDialog({ open, onClose, cameraId, deviceId, initialRoi, onSaved }: Props) {
  const [points, setPoints] = useState<Pt[]>(FULL_FRAME);
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    if (open) {
      setPoints(initialRoi && initialRoi.length >= 3 ? initialRoi : FULL_FRAME);
      setErr(null);
    }
  }, [open, initialRoi]);

  function addPoint() {
    // Split the longest edge, the most useful place to add a new corner.
    let bestIdx = 0, bestLen = -1;
    for (let i = 0; i < points.length; i++) {
      const a = points[i], b = points[(i + 1) % points.length];
      const len = Math.hypot(b[0] - a[0], b[1] - a[1]);
      if (len > bestLen) { bestLen = len; bestIdx = i; }
    }
    const a = points[bestIdx], b = points[(bestIdx + 1) % points.length];
    const mid: Pt = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
    const next = points.slice();
    next.splice(bestIdx + 1, 0, mid);
    setPoints(next);
  }

  function removeLastPoint() {
    if (points.length <= 3) return;
    setPoints(points.slice(0, -1));
  }

  async function save() {
    setSaving(true);
    setErr(null);
    try {
      const r = await fetch(`${API_BASE}/api/cameras/${cameraId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ detection_roi: points }),
      });
      if (!r.ok) {
        const d = await r.json().catch(() => ({}));
        throw new Error(d.detail || `HTTP ${r.status}`);
      }
      onSaved(points);
      onClose();
    } catch (e) {
      setErr(String(e));
    } finally {
      setSaving(false);
    }
  }

  async function clearRoi() {
    setSaving(true);
    setErr(null);
    try {
      const r = await fetch(`${API_BASE}/api/cameras/${cameraId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ detection_roi: [] }),
      });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      setPoints(FULL_FRAME);
      onSaved([]);
      onClose();
    } catch (e) {
      setErr(String(e));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(v) => !v && onClose()}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>Detection area</DialogTitle>
          <DialogDescription>
            Drag the corners so face, fire &amp; smoke, and vehicle detection only run
            inside this region. Leave it covering the whole frame (default) for no
            restriction.
          </DialogDescription>
        </DialogHeader>

        <PolygonEditor deviceId={deviceId} points={points} onChange={setPoints} />

        <div className="flex items-center gap-1.5">
          <Button type="button" size="sm" variant="outline" className="gap-1.5" onClick={addPoint}>
            <Plus size={13} /> Add point
          </Button>
          <Button
            type="button" size="sm" variant="outline" className="gap-1.5"
            onClick={removeLastPoint} disabled={points.length <= 3}
          >
            <Trash2 size={13} /> Remove point
          </Button>
          <Button type="button" size="sm" variant="outline" className="gap-1.5 ml-auto" onClick={clearRoi} disabled={saving}>
            <RotateCcw size={13} /> Reset (no restriction)
          </Button>
        </div>

        <p className="flex items-start gap-1.5 text-xs text-muted">
          <Info size={13} className="mt-0.5 shrink-0" />
          Shutter monitoring is unaffected, it already has its own region per shutter.
        </p>

        {err && <p className="text-xs text-destructive">{err}</p>}

        <div className="flex justify-end gap-2 pt-1">
          <Button type="button" variant="ghost" onClick={onClose} disabled={saving}>Cancel</Button>
          <Button type="button" className="gap-1.5" onClick={save} disabled={saving}>
            {saving ? <ZrkLoader size={14} /> : <Save size={14} />}
            Save area
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
