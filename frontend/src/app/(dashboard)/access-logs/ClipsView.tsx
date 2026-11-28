"use client";

import { PageLoading, ZrkLoader } from "@/components/ui/zrk-loader";
import { useState, useEffect, useCallback, useRef } from "react";
import {
  Play, Film, RefreshCw, Video, Search, Filter, Sparkles, Maximize2,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { MediaViewer } from "@/components/MediaViewer";
import { API_BASE } from "@/lib/api";
import { DateRangeFilter } from "@/components/filters/DateRangeFilter";
import { StatusFilterTabs } from "@/components/filters/StatusFilterTabs";
import { PageSizeSelect } from "@/components/filters/PageSizeSelect";
import { PaginationBar } from "@/components/filters/PaginationBar";
import { useDateRangeFilter } from "@/lib/useDateRangeFilter";
import { AccessStatusFilter, ACCESS_STATUS_TABS } from "@/lib/statusFilters";
import { resolvePageSize, ALL_CLIP_PAGE_SIZE } from "@/lib/pagination";
import { HAZARD_FILTER_OPTIONS } from "@/lib/accessLogDisplay";
import { ClipDetailsDialog } from "./ClipDetailsDialog";
import {
  Clip, media, clipPoster, clipTitle, fmtDate, fmtTime, StatusPills, captionIsPending,
} from "./clipShared";

interface CamOption {
  id: number;
  name: string;
  gate_label: string;
}

/**
 * How often to re-check clips whose caption is still being generated.
 *
 * Captions come from a background worker (backend/caption_worker.py) one at a
 * time, taking ~0.5s on a GPU and up to ~25s on CPU, so a clip that has just
 * been recorded is normally `pending` when the page first loads it. Rather than
 * make the operator refresh, poll while, and only while, something on screen
 * is waiting.
 */
const CAPTION_POLL_MS = 8000;

export function ClipsView({
  cameras,
  globalSearch = "",
}: {
  cameras: CamOption[];
  globalSearch?: string;
}) {
  const [clips, setClips]   = useState<Clip[]>([]);
  const [total, setTotal]   = useState(0);
  const [page, setPage]     = useState(0);
  const [camId, setCamId]   = useState<number | "all">("all");
  const [person, setPerson] = useState("");
  const [status, setStatus] = useState<AccessStatusFilter>("all");
  const [designation, setDesignation] = useState<string>("all");
  const [designations, setDesignations] = useState<string[]>([]);
  // "" = no filter · "any" = flagged from either source · a label = that one.
  const [flag, setFlag] = useState<string>("");
  const [loading, setLoad]  = useState(true);
  // Both dialogs key off the clip ID, never a copied Clip object: the caption
  // poll below rewrites entries in `clips`, and holding a stale copy would
  // freeze an open dialog on "Generating description..." forever.
  const [playId, setPlayId]       = useState<number | null>(null);
  const [detailsId, setDetailsId] = useState<number | null>(null);
  // Grid tiles are heavier than log rows, so "All" is capped lower here.
  const [pageSizeOption, setPageSizeOption] = useState("25");
  const pageSize = resolvePageSize(pageSizeOption, ALL_CLIP_PAGE_SIZE);

  const active  = clips.find((c) => c.id === playId)    ?? null;
  const details = clips.find((c) => c.id === detailsId) ?? null;

  useEffect(() => {
    (async () => {
      try {
        const res  = await fetch(`${API_BASE}/api/designations`);
        const data = await res.json();
        setDesignations(data.designations ?? []);
      } catch {}
    })();
  }, []);

  const dateFilter = useDateRangeFilter("all");
  const { range: { start: rangeStart, end: rangeEnd } } = dateFilter;

  const buildParams = useCallback(() => {
    const params = new URLSearchParams({
      limit:  String(pageSize),
      offset: String(page * pageSize),
      status,
    });
    if (camId !== "all") params.set("camera_id", String(camId));
    const q = (globalSearch || person).trim();
    if (q) params.set("search", q);
    if (person.trim()) params.set("person", person.trim());
    if (designation !== "all") params.set("designation", designation);
    if (flag) params.set("flag", flag);
    if (rangeStart) params.set("start", rangeStart);
    if (rangeEnd)   params.set("end", rangeEnd);
    return params;
  }, [page, pageSize, camId, person, status, designation, flag, rangeStart, rangeEnd, globalSearch]);

  // The poll reads the live params without itself depending on them, so a
  // filter change restarts the fetch (below) rather than the interval.
  const paramsRef = useRef(buildParams);
  paramsRef.current = buildParams;

  const load = useCallback(async () => {
    setLoad(true);
    try {
      const res  = await fetch(`${API_BASE}/api/clips?${buildParams()}`, { credentials: "include" });
      const data = await res.json();
      setClips(data.clips ?? []);
      setTotal(data.total ?? 0);
    } catch {
      setClips([]);
      setTotal(0);
    } finally {
      setLoad(false);
    }
  }, [buildParams]);

  useEffect(() => { load(); }, [load]);
  useEffect(() => { setPage(0); }, [camId, person, status, designation, flag, rangeStart, rangeEnd, globalSearch]);

  const awaitingCaption = clips.some(captionIsPending);

  useEffect(() => {
    if (!awaitingCaption) return;
    let cancelled = false;

    const timer = setInterval(async () => {
      // A background tab has nobody looking at it; don't spend requests (or
      // keep a laptop awake) captioning into the void.
      if (typeof document !== "undefined" && document.visibilityState === "hidden") return;
      try {
        const res  = await fetch(`${API_BASE}/api/clips?${paramsRef.current()}`, { credentials: "include" });
        const data = await res.json();
        if (cancelled) return;
        const fresh = new Map<number, Clip>((data.clips ?? []).map((c: Clip) => [c.id, c]));
        // MERGE ONLY THE CAPTION FIELDS, never replace the list. A clip
        // recorded while someone is reading this page would otherwise shift
        // every tile down mid-sentence, and re-sorting under the cursor is a
        // worse bug than a slightly stale count. `load()` is what picks up new
        // clips, on refresh or a filter change.
        setClips((prev) => prev.map((c) => {
          const f = fresh.get(c.id);
          if (!f || (f.caption === c.caption && f.caption_status === c.caption_status)) return c;
          return { ...c, caption: f.caption, caption_status: f.caption_status };
        }));
      } catch {
        // Offline or backend restarting, the next tick retries.
      }
    }, CAPTION_POLL_MS);

    return () => { cancelled = true; clearInterval(timer); };
  }, [awaitingCaption]);

  function handlePageSizeChange(value: string) {
    setPageSizeOption(value);
    setPage(0);
  }

  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const activeSrc  = active?.path ? media(active.path) : null;
  const activeIsVideo = !!active?.path && /\.(mp4|webm)$/i.test(active.path);
  const pendingCount = clips.filter(captionIsPending).length;

  return (
    <div className="space-y-4">
      <div className="flex flex-col gap-3">
        <StatusFilterTabs value={status} options={ACCESS_STATUS_TABS} onChange={setStatus} />

        <div className="flex items-center gap-2 flex-wrap">
          <select
            value={camId}
            onChange={(e) => setCamId(e.target.value === "all" ? "all" : Number(e.target.value))}
            className="h-8 text-xs font-medium border border-border rounded-md bg-card px-2.5 text-foreground"
          >
            <option value="all">All cameras</option>
            {cameras.map((c) => (
              <option key={c.id} value={c.id}>{c.name}</option>
            ))}
          </select>

          {designations.length > 0 && (
            <select
              value={designation}
              onChange={(e) => setDesignation(e.target.value)}
              className="h-8 text-xs font-medium border border-border rounded-md bg-card px-2.5 text-foreground"
            >
              <option value="all">All roles</option>
              {designations.map((d) => (
                <option key={d} value={d}>{d}</option>
              ))}
            </select>
          )}

          {/* Hazard filter. Unlike every other filter here this one is backed
              by a materialized column (clips.hazard_flags), a flag is derived
              on read for RENDERING, which a SQL WHERE cannot express. See
              database.recompute_hazard_flags(). */}
          <select
            value={flag}
            onChange={(e) => setFlag(e.target.value)}
            className={
              "h-8 text-xs font-medium border rounded-md px-2.5 " +
              (flag
                ? "border-warning/50 bg-warning/10 text-warning"
                : "border-border bg-card text-foreground")
            }
          >
            {HAZARD_FILTER_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>{o.label}</option>
            ))}
          </select>

          <DateRangeFilter
            mode={dateFilter.mode}
            fields={dateFilter.fields}
            onModeChange={dateFilter.setMode}
            onFieldChange={dateFilter.setField}
          />

          <div className="relative w-full sm:w-48">
            <Search size={12} className="absolute left-2.5 top-1/2 -translate-y-1/2 text-muted pointer-events-none" />
            <Input
              placeholder="Filter by person…"
              value={person}
              onChange={(e) => setPerson(e.target.value)}
              className="pl-8 h-8 text-xs"
            />
          </div>

          <Button variant="outline" size="sm" onClick={() => load()} className="gap-1.5">
            <RefreshCw size={13} strokeWidth={1.5} />
            Refresh
          </Button>

          <p className="text-xs text-muted flex items-center gap-1">
            <Filter size={12} />
            {loading ? "Loading…" : `${clips.length} of ${total.toLocaleString()} clip${total === 1 ? "" : "s"}`}
          </p>

          {/* Says why tiles are still changing after the page settled. */}
          {pendingCount > 0 && (
            <p className="text-xs text-muted flex items-center gap-1.5">
              <ZrkLoader size={12} />
              {pendingCount} AI description{pendingCount === 1 ? "" : "s"} generating…
            </p>
          )}

        </div>
      </div>

      <div className="flex justify-end">
        <PageSizeSelect
          id="clip-page-size"
          value={pageSizeOption}
          onChange={handlePageSizeChange}
        />
      </div>

      {total > 0 && (
        <div className="bg-card rounded-lg border border-border shadow-card px-4 py-2.5">
          <PaginationBar
            page={page}
            totalPages={totalPages}
            onPageChange={setPage}
            summary={
              pageSizeOption === "all"
                ? `Showing all ${total.toLocaleString()} clips`
                : `Showing ${page * pageSize + 1}–${Math.min((page + 1) * pageSize, total)} of ${total.toLocaleString()}${totalPages > 1 ? ` · Page ${page + 1} of ${totalPages}` : ""}`
            }
          />
        </div>
      )}

      {loading ? (
        <PageLoading />
      ) : clips.length === 0 ? (
        <div className="flex flex-col items-center justify-center h-56 text-center bg-card rounded-lg border border-border shadow-card">
          <Film size={22} className="text-muted mb-2" />
          <p className="text-sm font-semibold text-foreground">No clips match the current filters</p>
        </div>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
          {clips.map((c) => {
            const poster = clipPoster(c);
            return (
            /* A plain div, not a button: the tile now holds TWO controls (play
               and "See more"), and a button inside a button is invalid HTML
               that React will refuse to render predictably. */
            <div key={c.id}
              className="group text-left bg-card rounded-lg border border-border shadow-card hover:shadow-card-hover overflow-hidden transition-shadow flex flex-col">
              <button
                type="button"
                onClick={() => setPlayId(c.id)}
                className="relative aspect-video bg-accent overflow-hidden block w-full"
                aria-label={`Play clip: ${clipTitle(c)}`}
              >
                {poster && (
                  /* eslint-disable-next-line @next/next/no-img-element */
                  <img
                    src={poster}
                    alt="Event thumbnail"
                    className="w-full h-full object-cover"
                    loading="lazy"
                    decoding="async"
                  />
                )}
                <span className="absolute inset-0 flex items-center justify-center bg-black/0 group-hover:bg-black/20 transition-colors">
                  <span className="w-10 h-10 rounded-full bg-black/55 flex items-center justify-center">
                    <Play size={18} className="text-white ml-0.5" />
                  </span>
                </span>
                {c.duration_ms > 0 && (
                  <span className="absolute bottom-2 right-2 bg-black/65 text-white text-[10px] px-1.5 py-0.5 rounded">
                    {(c.duration_ms / 1000).toFixed(1)}s
                  </span>
                )}
              </button>
              <div className="p-3 space-y-2 flex flex-col flex-1">
                <div className="flex items-start justify-between gap-2">
                  <p className="text-sm font-semibold text-foreground truncate">{clipTitle(c)}</p>
                  <span className="text-[11px] text-muted shrink-0">{fmtTime(c.start_ts)}</span>
                </div>
                {c.description && (
                  /* Clamped so a two-sentence description can't make one tile
                     taller than the rest of the grid row. */
                  <p className="text-xs leading-snug text-muted line-clamp-2" title={c.description}>
                    {c.description}
                  </p>
                )}

                {/* SUBORDINATE TO THE FACTS ABOVE, AND MARKED AS MACHINE-MADE.
                    This is not decoration: `description` is what the pipeline
                    established and `caption` is what a model thinks it saw, so
                    an operator auditing a record that gates a physical door
                    must be able to tell them apart at a glance. The icon plus
                    the lighter weight is that signal, never merge the two
                    sentences into one paragraph. */}
                {c.caption ? (
                  <p
                    /* line-clamp lives on the inner span, not here: it sets
                       display:-webkit-box, which would cancel this flex row. */
                    className="flex items-start gap-1.5 text-xs leading-snug text-muted/80 italic"
                    title={`AI description: ${c.caption}`}
                  >
                    <Sparkles size={11} className="mt-[3px] shrink-0 opacity-70" aria-hidden />
                    <span className="line-clamp-2">
                      <span className="sr-only">AI description: </span>
                      {c.caption}
                    </span>
                  </p>
                ) : captionIsPending(c) ? (
                  /* The worker is one thread and can be minutes behind on a
                     backlog, so this placeholder is a normal steady state, not
                     a brief flash. It must read as "not yet", never as an
                     error. */
                  <p className="flex items-center gap-1.5 text-xs text-muted/60 italic">
                    <ZrkLoader size={11} />
                    Generating AI description…
                  </p>
                ) : null}

                <StatusPills c={c} />
                <div className="flex items-center gap-1.5 text-[11px] text-muted mt-auto pt-1">
                  <Video size={11} />
                  <span className="truncate">{c.camera_name || `Camera ${c.camera_id ?? "?"}`}</span>
                  <span className="ml-auto">{fmtDate(c.start_ts)}</span>
                </div>
                <button
                  type="button"
                  onClick={() => setDetailsId(c.id)}
                  className="flex items-center justify-center gap-1.5 w-full text-[11px] font-medium text-muted hover:text-foreground border-t border-border pt-2 -mx-3 -mb-3 px-3 pb-2.5 hover:bg-accent/40 transition-colors rounded-b-lg"
                >
                  <Maximize2 size={11} strokeWidth={1.5} />
                  See more
                </button>
              </div>
            </div>
            );
          })}
        </div>
      )}

      {total > 0 && (
        <div className="bg-card rounded-lg border border-border shadow-card px-4 py-2.5">
          <PaginationBar
            page={page}
            totalPages={totalPages}
            onPageChange={setPage}
            summary={
              pageSizeOption === "all"
                ? `Showing all ${total.toLocaleString()} clips`
                : `Showing ${page * pageSize + 1}–${Math.min((page + 1) * pageSize, total)} of ${total.toLocaleString()}${totalPages > 1 ? ` · Page ${page + 1} of ${totalPages}` : ""}`
            }
          />
        </div>
      )}

      <ClipDetailsDialog
        clip={details}
        onClose={() => setDetailsId(null)}
        onPlay={(c) => { setDetailsId(null); setPlayId(c.id); }}
      />

      <MediaViewer
        src={activeSrc}
        onClose={() => setPlayId(null)}
        title={active ? `${clipTitle(active)} · ${fmtDate(active.start_ts)} ${fmtTime(active.start_ts)}` : undefined}
        downloadName={active ? `clip-${active.id}` : "clip"}
        mediaType={activeIsVideo ? "video" : "image"}
      />
    </div>
  );
}
