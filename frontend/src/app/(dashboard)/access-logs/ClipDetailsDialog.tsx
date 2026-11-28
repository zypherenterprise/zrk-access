"use client";

import { ZrkLoader } from "@/components/ui/zrk-loader";
/**
 * The expanded clip card: everything the grid tile truncates, centred and full
 * size.
 *
 * The grid clamps both the factual description and the model caption to two
 * lines so one tile cannot stretch its row, good for scanning, useless for
 * actually reading a long caption. This is where the full text lives.
 *
 * The two sentences stay visually separated here exactly as they are on the
 * card, and for the same reason: `description` is what the pipeline
 * established and `caption` is what a model guessed from pixels. An operator
 * auditing a record that gates a physical door has to be able to tell an
 * assertion from an observation, and the bigger the surface the more important
 * that is, this view is where someone will look when a caption says something
 * surprising.
 */

import { Play, Video, Clock, Users, Sparkles, AlertTriangle } from "lucide-react";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import {
  Clip, clipPoster, clipTitle, fmtDate, fmtTime, titleName, StatusPills, captionIsPending,
} from "./clipShared";
import { HazardChip, hazardExplanation } from "@/lib/accessLogDisplay";

function Row({ icon, label, value }: { icon: React.ReactNode; label: string; value: string }) {
  return (
    <div className="flex items-start gap-2 min-w-0">
      <span className="text-muted mt-0.5 shrink-0">{icon}</span>
      <div className="min-w-0">
        <p className="text-[11px] uppercase tracking-wide text-muted">{label}</p>
        <p className="text-xs text-foreground truncate">{value}</p>
      </div>
    </div>
  );
}

export function ClipDetailsDialog({
  clip,
  onClose,
  onPlay,
}: {
  clip: Clip | null;
  onClose: () => void;
  onPlay: (c: Clip) => void;
}) {
  // Radix keeps the node mounted through its close animation, so every field
  // below must tolerate `clip` being null on the final frames.
  const open = clip !== null;
  const poster = clip ? clipPoster(clip, 960) : null;

  return (
    <Dialog open={open} onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent className="max-w-2xl">
        {clip && (
          <>
            <DialogHeader>
              <DialogTitle className="pr-8">{clipTitle(clip)}</DialogTitle>
              <p className="text-xs text-muted">
                {fmtDate(clip.start_ts)} · {fmtTime(clip.start_ts)}
              </p>
            </DialogHeader>

            <div className="space-y-4">
              <button
                type="button"
                onClick={() => onPlay(clip)}
                className="group relative block w-full aspect-video rounded-md overflow-hidden bg-accent"
                aria-label="Play clip"
              >
                {poster && (
                  /* eslint-disable-next-line @next/next/no-img-element */
                  <img src={poster} alt="" className="w-full h-full object-cover" />
                )}
                <span className="absolute inset-0 flex items-center justify-center bg-black/10 group-hover:bg-black/25 transition-colors">
                  <span className="w-12 h-12 rounded-full bg-black/60 flex items-center justify-center">
                    <Play size={22} className="text-white ml-1" />
                  </span>
                </span>
              </button>

              <StatusPills c={clip} />

              <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
                <Row
                  icon={<Video size={13} />}
                  label="Camera"
                  value={clip.camera_gate_label || clip.camera_name || `Camera ${clip.camera_id ?? "?"}`}
                />
                <Row
                  icon={<Clock size={13} />}
                  label="Duration"
                  value={clip.duration_ms > 0 ? `${(clip.duration_ms / 1000).toFixed(1)}s` : "-"}
                />
                <Row
                  icon={<Users size={13} />}
                  label="Detections"
                  value={String(clip.detections)}
                />
              </div>

              {clip.names.length > 0 && (
                <div className="flex flex-wrap gap-1.5">
                  {clip.names.map((n) => (
                    <span
                      key={n}
                      className="rounded-full border border-border bg-accent/50 text-[11px] px-2 py-0.5 text-foreground"
                    >
                      {titleName(n)}
                    </span>
                  ))}
                </div>
              )}

              {/* HAZARDS. Lead the body, because this is the reason someone
                  opened the card. Each one states its own provenance in full:
                  the compact chip elsewhere can only carry a tooltip, and the
                  difference between "the detector confirmed smoke" and "a
                  model said the word smoke" is exactly what an operator needs
                  spelled out before acting on it. */}
              {clip.flags && clip.flags.length > 0 && (
                <div className="space-y-2">
                  <p className="text-[11px] uppercase tracking-wide text-muted mb-1">Flagged</p>
                  {clip.flags.map((f) => (
                    <div key={`${f.source}:${f.label}`} className="space-y-1">
                      <HazardChip flag={f} />
                      <p className="text-[11px] leading-relaxed text-muted/80">
                        {hazardExplanation(f)}
                      </p>
                    </div>
                  ))}
                </div>
              )}

              {/* THE FACTS. Leads, upright, full weight, this is what the
                  system knows, not what it thinks. */}
              {clip.description && (
                <div>
                  <p className="text-[11px] uppercase tracking-wide text-muted mb-1">Event</p>
                  <p className="text-sm leading-relaxed text-foreground">{clip.description}</p>
                </div>
              )}

              {/* THE MODEL. Subordinate, italic, sparkle-marked, and explicitly
                  labelled as machine-generated, the label is spelled out here
                  because the card only has room for an icon. */}
              <div>
                <p className="text-[11px] uppercase tracking-wide text-muted mb-1 flex items-center gap-1.5">
                  <Sparkles size={11} />
                  AI description
                </p>
                {clip.caption ? (
                  <>
                    <p className="text-sm leading-relaxed text-muted italic">{clip.caption}</p>
                    <p className="text-[11px] text-muted/70 mt-1.5">
                      Generated from a single frame by a local vision model. It describes
                      appearance only and can be wrong, the event line above is authoritative.
                    </p>
                  </>
                ) : captionIsPending(clip) ? (
                  <p className="text-sm text-muted italic flex items-center gap-2">
                    <ZrkLoader size={13} />
                    Generating description…
                  </p>
                ) : clip.caption_status === "failed" ? (
                  <p className="text-sm text-muted/80 italic flex items-center gap-2">
                    <AlertTriangle size={13} />
                    No description could be generated for this clip.
                  </p>
                ) : (
                  <p className="text-sm text-muted/80 italic">
                    {clip.caption_status === "disabled"
                      /* Covers both "the feature was off" and "this clip
                         predates the feature" - the row cannot tell them
                         apart, so the wording must be true of both. */
                      ? "AI descriptions were not enabled when this clip was recorded."
                      : "No description available for this clip."}
                  </p>
                )}
              </div>
            </div>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
