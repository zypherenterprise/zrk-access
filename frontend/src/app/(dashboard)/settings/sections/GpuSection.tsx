"use client";

/**
 * Settings > GPU & Performance.
 *
 * Answers two questions an operator on this deployment actually has:
 *
 *  1. "How much VRAM is left?", this card is SHARED with the captioning VLM
 *     (Ollama, a separate host process) and the desktop session, so the number
 *     that matters is whole-card free memory, not what this process allocated.
 *     A per-process figure would report acres of free VRAM on a card Ollama has
 *     already filled. The per-process breakdown below comes from nvidia-smi and
 *     is what makes "who is holding it" answerable without shelling into the host.
 *
 *  2. "Did everything move to the GPU?", no, and the placement table says so.
 *     YuNet (face detection) and PaddleOCR are still CPU and cannot be moved,
 *     and the live-feed/clip encoder is CPU too, which is why the stream rates
 *     are shown here rather than on a separate page: raising them spends the
 *     CPU the GPU freed, never the GPU itself.
 */

import { useCallback, useEffect, useState } from "react";
import {
  RefreshCw, Cpu, Zap, Video, AlertTriangle, CheckCircle2, Thermometer,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardHeader, CardTitle, CardContent } from "@/components/ui/card";
import { API_BASE as API } from "@/lib/api";
import { LIVE_FETCH } from "@/lib/live-fetch";

interface GpuProcess { pid: number | null; name: string; used_mb: number }
interface Placement { stage: string; device: string; gpu: boolean; note: string }

interface GpuReport {
  available: boolean;
  reason?: string;
  name?: string;
  driver?: string | null;
  total_mb?: number;
  used_mb?: number;
  free_mb?: number;
  utilization_pct?: number | null;
  temperature_c?: number | null;
  device?: string;
  caps?: {
    ort_arena_cap_mb: number;
    torch_mem_fraction: number | null;
    torch_cap_mb: number | null;
  };
  process?: { torch_allocated_mb?: number; torch_reserved_mb?: number };
  processes?: GpuProcess[];
  placement?: Placement[];
  stream?: {
    target_fps: number;
    live_fps?: number;
    idle_fps: number;
    idle_after_secs: number;
    max_width: number;
    live_max_width?: number;
    jpeg_quality: number;
    live_jpeg_quality?: number;
    clip_fps: number;
    clip_enabled: boolean;
    cameras_running: number;
  };
}

/** Poll interval. VRAM moves when a model loads or the VLM captions a clip , 
 *  seconds, not milliseconds. The backend caches its nvidia-smi calls for 3 s,
 *  so polling faster than that would only re-serve the same numbers. */
const POLL_MS = 5000;

const fmtGb = (mb?: number | null) =>
  mb == null ? "-" : mb >= 1024 ? `${(mb / 1024).toFixed(1)} GB` : `${mb} MB`;

export function GpuSection() {
  const [data, setData] = useState<GpuReport | null>(null);
  const [error, setError] = useState(false);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    try {
      const r = await fetch(`${API}/api/gpu`, LIVE_FETCH);
      if (!r.ok) throw new Error(String(r.status));
      setData(await r.json());
      setError(false);
    } catch {
      setError(true);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
    const id = setInterval(load, POLL_MS);
    return () => clearInterval(id);
  }, [load]);

  const total = data?.total_mb ?? 0;
  const used = data?.used_mb ?? 0;
  const usedPct = total > 0 ? Math.min(100, (used / total) * 100) : 0;
  // Amber past 80%, red past 92%. The thresholds are about the NEXT model load
  // succeeding, not about this process being in trouble. Ollama spills to CPU
  // (and gets ~20x slower) rather than failing loudly when the card is full.
  const barTone =
    usedPct >= 92 ? "bg-destructive" : usedPct >= 80 ? "bg-warning" : "bg-primary";

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-foreground">GPU &amp; Performance</h2>
          <p className="text-sm text-muted mt-0.5">
            Live VRAM usage for the whole card, which stage runs on which device, and
            the live-feed rates. Refreshes every {POLL_MS / 1000}s.
          </p>
        </div>
        <Button variant="outline" size="sm" onClick={load} className="gap-1.5">
          <RefreshCw size={13} /> Refresh
        </Button>
      </div>

      {error && (
        <div className="flex items-start gap-2 px-3 py-2.5 rounded-md bg-destructive/8 border border-destructive/20 text-sm text-destructive">
          <AlertTriangle size={14} className="mt-0.5 shrink-0" />
          <p>Cannot reach the backend for GPU status.</p>
        </div>
      )}

      {/* ── VRAM ─────────────────────────────────────────────────────────── */}
      <Card>
        <CardHeader>
          <div className="flex items-center justify-between gap-3">
            <CardTitle>Video Memory (VRAM)</CardTitle>
            {data && (
              <span
                className={`inline-flex items-center gap-1.5 text-xs font-medium px-2 py-1 rounded-md ${
                  data.available
                    ? "bg-success/10 text-success"
                    : "bg-warning/10 text-warning"
                }`}
              >
                {data.available ? <CheckCircle2 size={12} /> : <AlertTriangle size={12} />}
                {data.available ? "GPU active" : "CPU only"}
              </span>
            )}
          </div>
        </CardHeader>
        <CardContent className="space-y-4">
          {loading && !data ? (
            <p className="text-sm text-muted">Reading device…</p>
          ) : !data?.available ? (
            <div className="space-y-2">
              <p className="text-sm text-foreground">
                No usable CUDA device is visible to the backend.
              </p>
              <p className="text-xs text-muted">{data?.reason}</p>
              <p className="text-xs text-muted">
                Detection still runs, on the CPU, several times slower. This state is
                intentional (a driver fault degrades the gate rather than locking it),
                which is exactly why it has no other visible symptom.
              </p>
            </div>
          ) : (
            <>
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <p className="text-sm font-medium text-foreground">{data.name}</p>
                <p className="text-xs text-muted font-mono">
                  {data.driver ? `driver ${data.driver} · ` : ""}
                  {data.device}
                </p>
              </div>

              <div>
                <div className="h-3 w-full rounded-full bg-accent overflow-hidden">
                  <div
                    className={`h-full ${barTone} transition-[width] duration-500 ease-out`}
                    style={{ width: `${usedPct}%` }}
                  />
                </div>
                <div className="flex justify-between mt-1.5 text-xs text-muted">
                  <span>
                    <span className="font-semibold text-foreground">{fmtGb(used)}</span> used
                    {" "}({usedPct.toFixed(0)}%)
                  </span>
                  <span>
                    <span className="font-semibold text-foreground">{fmtGb(data.free_mb)}</span> free
                    {" "}of {fmtGb(total)}
                  </span>
                </div>
              </div>

              <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                <Stat label="Total" value={fmtGb(total)} />
                <Stat label="In use" value={fmtGb(used)} />
                <Stat label="Available" value={fmtGb(data.free_mb)} />
                <Stat
                  label="GPU load"
                  value={data.utilization_pct == null ? "-" : `${data.utilization_pct}%`}
                  icon={Zap}
                />
              </div>

              {data.temperature_c != null && (
                <p className="flex items-center gap-1.5 text-xs text-muted">
                  <Thermometer size={12} /> {data.temperature_c}&deg;C
                </p>
              )}

              {/* Why the free figure includes other processes. */}
              <p className="text-xs text-muted pt-3 border-t border-border">
                These are whole-card figures, including other processes on this machine
                (the clip-captioning model, the remote-desktop session, the desktop
                itself). That is deliberate: how much is free overall is what decides
                whether the next model load succeeds.
              </p>
            </>
          )}
        </CardContent>
      </Card>

      {/* ── Who is holding it ────────────────────────────────────────────── */}
      {data?.available && (data.processes?.length || data.caps) && (
        <Card>
          <CardHeader>
            <CardTitle>What is using it</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            {data.processes?.length ? (
              <div className="space-y-2">
                {data.processes.map((p) => (
                  <div key={`${p.pid}-${p.name}`} className="flex items-center gap-3">
                    <div className="flex-1 min-w-0">
                      <p className="text-sm text-foreground truncate">{p.name}</p>
                      <p className="text-[10px] text-muted font-mono">pid {p.pid ?? "-"}</p>
                    </div>
                    <div className="w-28 sm:w-40 h-1.5 rounded-full bg-accent overflow-hidden shrink-0">
                      <div
                        className="h-full bg-primary/70"
                        style={{ width: `${total > 0 ? Math.min(100, (p.used_mb / total) * 100) : 0}%` }}
                      />
                    </div>
                    <span className="text-xs font-mono text-foreground w-16 text-right shrink-0">
                      {fmtGb(p.used_mb)}
                    </span>
                  </div>
                ))}
              </div>
            ) : (
              <p className="text-xs text-muted">
                Per-process breakdown unavailable, <code>nvidia-smi</code> is not
                reachable from the backend container. The totals above still come
                straight from the driver.
              </p>
            )}

            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 pt-3 border-t border-border">
              <Stat label="This backend (PyTorch held)" value={fmtGb(data.process?.torch_reserved_mb)} />
              <Stat label="Face-model arena cap" value={fmtGb(data.caps?.ort_arena_cap_mb)} />
              <Stat
                label="Detector cap"
                value={
                  data.caps?.torch_cap_mb == null
                    ? "uncapped"
                    : `${fmtGb(data.caps.torch_cap_mb)} (${Math.round((data.caps.torch_mem_fraction ?? 0) * 100)}%)`
                }
              />
            </div>
            <p className="text-xs text-muted">
              Both caps exist so this backend cannot starve the captioning model, neither
              allocator bounds itself, and the loser of an unbounded race is whichever
              model loads second.
            </p>
          </CardContent>
        </Card>
      )}

      {/* ── Placement ────────────────────────────────────────────────────── */}
      {data?.placement?.length ? (
        <Card>
          <CardHeader>
            <CardTitle>Where each stage runs</CardTitle>
          </CardHeader>
          <CardContent className="space-y-2.5">
            {data.placement.map((p) => (
              <div key={p.stage} className="flex items-start gap-2.5">
                {p.gpu ? (
                  <Zap size={14} className="mt-0.5 shrink-0 text-success" />
                ) : (
                  <Cpu size={14} className="mt-0.5 shrink-0 text-muted" />
                )}
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-baseline gap-x-2">
                    <p className="text-sm font-medium text-foreground">{p.stage}</p>
                    <span className="text-[10px] font-mono uppercase tracking-wide text-muted">
                      {p.device}
                    </span>
                  </div>
                  <p className="text-xs text-muted">{p.note}</p>
                </div>
              </div>
            ))}
            <p className="text-xs text-muted pt-2 border-t border-border">
              &ldquo;Running on the GPU&rdquo; does not mean every stage moved. Face
              detection is OpenCV&rsquo;s DNN module and the published builds ship no CUDA
              support, so it stays the largest per-frame CPU cost in the system.
            </p>
          </CardContent>
        </Card>
      ) : null}

      {/* ── Feed rates ───────────────────────────────────────────────────── */}
      {data?.stream && (
        <Card>
          <CardHeader>
            <CardTitle>Live feed &amp; clip rates</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
              <Stat
                label="Live monitor"
                value={`${data.stream.live_fps ?? data.stream.target_fps} fps`}
                icon={Video}
              />
              <Stat label="Dashboard preview" value={`${data.stream.target_fps} fps`} />
              <Stat label="Idle" value={`${data.stream.idle_fps} fps`} />
              <Stat label="Recorded clips" value={data.stream.clip_enabled ? `${data.stream.clip_fps} fps` : "off"} />
              <Stat
                label="Live width"
                value={`${data.stream.live_max_width ?? data.stream.max_width}px`}
              />
              <Stat label="Preview width" value={`${data.stream.max_width}px`} />
              <Stat
                label="Live JPEG"
                value={String(data.stream.live_jpeg_quality ?? data.stream.jpeg_quality)}
              />
              <Stat label="Preview JPEG" value={String(data.stream.jpeg_quality)} />
            </div>
            <p className="text-xs text-muted">
              The kiosk encodes at the live rate only while <span className="text-foreground font-medium">/monitor</span>{" "}
              is open. A camera nobody is watching drops to{" "}
              <span className="text-foreground font-medium">{data.stream.idle_fps} fps</span>{" "}
              after {data.stream.idle_after_secs}s, on{" "}
              {data.stream.cameras_running} running camera
              {data.stream.cameras_running === 1 ? "" : "s"} that is the single largest
              saving on the feed path.
            </p>
            <p className="text-xs text-muted pt-2 border-t border-border">
              Video capture, resizing and encoding are CPU and network work, not GPU , 
              moving detection to the GPU is what freed the headroom for these rates, but
              raising them further spends CPU and link bandwidth. Tune with{" "}
              <code className="text-foreground">STREAM_LIVE_FPS</code>,{" "}
              <code className="text-foreground">STREAM_LIVE_MAX_WIDTH</code>,{" "}
              <code className="text-foreground">STREAM_TARGET_FPS</code> and{" "}
              <code className="text-foreground">STREAM_IDLE_FPS</code> in{" "}
              <code className="text-foreground">.env</code>. A camera can never stream
              faster than it films.
            </p>
          </CardContent>
        </Card>
      )}
    </div>
  );
}

function Stat({
  label, value, icon: Icon,
}: { label: string; value: string; icon?: React.ElementType }) {
  return (
    <div className="rounded-md border border-border bg-accent/40 px-3 py-2">
      <p className="text-[10px] font-semibold text-muted uppercase tracking-wide flex items-center gap-1">
        {Icon ? <Icon size={11} /> : null}
        {label}
      </p>
      <p className="text-sm font-semibold text-foreground mt-0.5">{value}</p>
    </div>
  );
}
