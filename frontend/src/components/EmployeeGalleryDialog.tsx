"use client";

/**
 * Per-employee embedding gallery + augmentation review (§8.5).
 *
 * The human-visible backstop for Phase 2: every stored vector is shown as *the
 * face that produced it*, so a wrong auto-augmentation is caught by eye and
 * removed. Two sections:
 *   1. Active embeddings, thumbnail grid with source/bin/date/score badges,
 *      per-tile delete + a "remove all gate-augmented" bulk action.
 *   2. Pending gate captures, holding-area proposals with Approve / Reject.
 */

import { PageLoading, ZrkLoader } from "@/components/ui/zrk-loader";
import { useState, useCallback, useEffect } from "react";
import {
  Trash2, CheckCircle, XCircle, RefreshCw, ArrowUp, ArrowDown, ArrowLeft,
  ArrowRight, ArrowUpLeft, ArrowUpRight, ArrowDownLeft, ArrowDownRight, Circle,
  Sparkles, ShieldCheck, Layers,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import { API_BASE as API } from "@/lib/api";
import { cn } from "@/lib/utils";

interface Embedding {
  stem: string; thumb_url: string | null; source: string;
  yaw_bin: string; pitch_bin: string; bin: string;
  score: number | null; date: string; has_thumb: boolean;
}
interface Augment {
  stem: string; thumb_url: string; bin: string; yaw_bin: string; pitch_bin: string;
  score: number | null; match_confidence: number | null; camera: string; date: string;
}
interface Props {
  open: boolean; name: string; onClose: () => void; onChanged: () => void;
}

const ARROW: Record<string, LucideIcon> = {
  center: Circle, up: ArrowUp, down: ArrowDown, left: ArrowLeft, right: ArrowRight,
  "up-left": ArrowUpLeft, "up-right": ArrowUpRight,
  "down-left": ArrowDownLeft, "down-right": ArrowDownRight,
};

const SOURCE_STYLE: Record<string, string> = {
  webcam:       "bg-primary/10 text-primary border-primary/30",
  gate_augment: "bg-warning/15 text-warning border-warning/30",
  photo:        "bg-accent text-muted border-border",
  queue:        "bg-accent text-muted border-border",
  legacy:       "bg-accent text-muted border-border",
};
const SOURCE_LABEL: Record<string, string> = {
  webcam: "webcam", gate_augment: "gate-augment", photo: "photo",
  queue: "queue", legacy: "legacy",
};

export default function EmployeeGalleryDialog({ open, name, onClose, onChanged }: Props) {
  const [embeddings, setEmbeddings] = useState<Embedding[]>([]);
  const [augments, setAugments] = useState<Augment[]>([]);
  const [coverage, setCoverage] = useState<Record<string, number>>({});
  const [grid, setGrid] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const display = name.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());

  const load = useCallback(async () => {
    setLoading(true); setErr(null);
    try {
      const [e, a] = await Promise.all([
        fetch(`${API}/api/faces/${encodeURIComponent(name)}/embeddings`).then((r) => r.json()),
        fetch(`${API}/api/faces/${encodeURIComponent(name)}/augmentations`).then((r) => r.json()),
      ]);
      setEmbeddings(e.embeddings ?? []);
      setCoverage(e.coverage ?? {});
      setGrid(e.grid ?? []);
      setAugments(a.augmentations ?? []);
    } catch {
      setErr("Could not load embeddings.");
    } finally {
      setLoading(false);
    }
  }, [name]);

  useEffect(() => { if (open) load(); }, [open, load]);

  const augmentCount = embeddings.filter((e) => e.source === "gate_augment").length;

  const deleteOne = useCallback(async (stem: string) => {
    if (embeddings.length <= 1) {
      if (!confirm("This is the person's ONLY embedding, deleting it stops them being recognised. Continue?")) return;
    }
    setBusy(stem);
    try {
      const force = embeddings.length <= 1 ? "?force=1" : "";
      const r = await fetch(`${API}/api/faces/${encodeURIComponent(name)}/embeddings/${stem}${force}`, { method: "DELETE" });
      if (!r.ok) { const d = await r.json().catch(() => ({})); setErr(d.detail ?? "Delete failed."); }
      await load(); onChanged();
    } finally { setBusy(null); }
  }, [embeddings.length, name, load, onChanged]);

  const removeAugmented = useCallback(async () => {
    if (!confirm(`Remove all ${augmentCount} gate-augmented embedding(s) for ${display}? Their original enrolment stays intact.`)) return;
    setBusy("bulk");
    try {
      await fetch(`${API}/api/faces/${encodeURIComponent(name)}/embeddings?source=gate_augment`, { method: "DELETE" });
      await load(); onChanged();
    } finally { setBusy(null); }
  }, [augmentCount, display, name, load, onChanged]);

  const review = useCallback(async (stem: string, action: "approve" | "reject") => {
    setBusy(stem);
    try {
      await fetch(`${API}/api/faces/${encodeURIComponent(name)}/augmentations/${stem}/${action}`, { method: "POST" });
      await load(); onChanged();
    } finally { setBusy(null); }
  }, [name, load, onChanged]);

  const BinBadge = ({ bin }: { bin: string }) => {
    const A = ARROW[bin] ?? Circle;
    return (
      <span className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-accent text-foreground text-[10px] font-medium">
        <A size={9} /> {bin}
      </span>
    );
  };

  return (
    <Dialog open={open} onOpenChange={(v) => !v && onClose()}>
      <DialogContent className="max-w-2xl max-h-[92vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Layers size={16} className="text-primary" /> {display}. Face Gallery
          </DialogTitle>
          <DialogDescription>
            Every stored embedding shown as the face that produced it. Delete a wrong
            face, or review pending gate captures.
          </DialogDescription>
        </DialogHeader>

        {err && (
          <div className="flex items-center gap-2 px-3 py-2 rounded-md text-sm bg-destructive/10 border border-destructive/20 text-destructive">
            <XCircle size={14} /> {err}
          </div>
        )}

        {/* Coverage summary */}
        {grid.length > 0 && (
          <div className="flex flex-wrap gap-1.5">
            {grid.map((b) => {
              const n = coverage[b] ?? 0;
              const A = ARROW[b] ?? Circle;
              return (
                <span key={b} title={`${b}: ${n}`} className={cn(
                  "inline-flex items-center gap-1 px-2 py-0.5 rounded text-[10px] border",
                  n > 0 ? "bg-success/10 border-success/30 text-success" : "bg-card border-border text-muted")}>
                  <A size={10} /> {b}{n > 1 ? ` ×${n}` : ""}
                </span>
              );
            })}
          </div>
        )}

        {/* Pending gate captures */}
        {augments.length > 0 && (
          <div className="rounded-lg border border-warning/30 bg-warning/5 p-3">
            <p className="text-sm font-medium text-foreground mb-2 flex items-center gap-1.5">
              <Sparkles size={14} className="text-warning" />
              Pending gate captures ({augments.length})
            </p>
            <p className="text-[11px] text-muted mb-2">
              Proposed from the live gate feed. Reject any that isn&apos;t clearly {display}.
            </p>
            <div className="grid grid-cols-3 sm:grid-cols-4 gap-2">
              {augments.map((a) => (
                <div key={a.stem} className="rounded-md border border-border bg-card overflow-hidden">
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img src={`${API}${a.thumb_url}`} alt={a.bin} className="w-full aspect-square object-cover" />
                  <div className="p-1.5 space-y-1">
                    <div className="flex items-center justify-between">
                      <BinBadge bin={a.bin} />
                      {a.match_confidence != null && (
                        <span className="text-[10px] text-muted">{Math.round(a.match_confidence * 100)}%</span>
                      )}
                    </div>
                    <div className="flex gap-1">
                      <Button size="sm" variant="success" className="h-6 flex-1 px-1 text-[10px]"
                        disabled={busy === a.stem} onClick={() => review(a.stem, "approve")}>
                        <CheckCircle size={11} />
                      </Button>
                      <Button size="sm" variant="destructive" className="h-6 flex-1 px-1 text-[10px]"
                        disabled={busy === a.stem} onClick={() => review(a.stem, "reject")}>
                        <XCircle size={11} />
                      </Button>
                    </div>
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* Active embeddings */}
        <div>
          <div className="flex items-center justify-between mb-2">
            <p className="text-sm font-medium text-foreground flex items-center gap-1.5">
              <ShieldCheck size={14} className="text-success" />
              Active embeddings ({embeddings.length})
            </p>
            <div className="flex items-center gap-1.5">
              {augmentCount > 0 && (
                <Button size="sm" variant="outline" className="h-7 gap-1 text-[11px] text-warning"
                  disabled={busy === "bulk"} onClick={removeAugmented}>
                  <Trash2 size={12} /> Remove gate-augmented ({augmentCount})
                </Button>
              )}
              <Button size="sm" variant="ghost" className="h-7 gap-1 text-[11px]" onClick={load}>
                <RefreshCw size={12} /> Refresh
              </Button>
            </div>
          </div>

          {loading ? (
            <PageLoading className="h-32" />
          ) : embeddings.length === 0 ? (
            <p className="text-sm text-muted text-center py-6">No embeddings stored.</p>
          ) : (
            <div className="grid grid-cols-3 sm:grid-cols-5 gap-2">
              {embeddings.map((e) => (
                <div key={e.stem} className="group relative rounded-md border border-border bg-card overflow-hidden">
                  {e.thumb_url ? (
                    // eslint-disable-next-line @next/next/no-img-element
                    <img src={`${API}${e.thumb_url}`} alt={e.bin} className="w-full aspect-square object-cover" />
                  ) : (
                    <div className="w-full aspect-square flex items-center justify-center bg-accent text-muted text-[10px] text-center px-1">
                      no image{e.source === "legacy" && <><br />(legacy)</>}
                    </div>
                  )}
                  <button
                    onClick={() => deleteOne(e.stem)}
                    disabled={busy === e.stem}
                    title="Delete this embedding"
                    className="absolute top-1 right-1 w-6 h-6 rounded-full bg-black/60 text-white flex items-center justify-center opacity-0 group-hover:opacity-100 hover:bg-destructive transition-opacity">
                    {busy === e.stem ? (
                      <ZrkLoader size={14} onPrimary />
                    ) : <Trash2 size={12} />}
                  </button>
                  <div className="p-1 space-y-1">
                    <BinBadge bin={e.bin} />
                    <div className="flex items-center justify-between gap-1">
                      <span className={cn("px-1 py-0.5 rounded text-[9px] border", SOURCE_STYLE[e.source] ?? SOURCE_STYLE.legacy)}>
                        {SOURCE_LABEL[e.source] ?? e.source}
                      </span>
                      {e.score != null && (
                        <span className="text-[9px] text-muted">{Math.round(e.score * 100)}%</span>
                      )}
                    </div>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="flex justify-end pt-1">
          <Button variant="outline" onClick={onClose}>Close</Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
