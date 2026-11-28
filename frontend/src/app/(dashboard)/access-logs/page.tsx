"use client";

import { useState, useEffect, useCallback } from "react";
import { useSearchParams, useRouter, usePathname } from "next/navigation";
import { Filter, Download, RefreshCw, Users, List, ChevronRight, ScrollText, Film, X } from "lucide-react";
import { PageLoading } from "@/components/ui/zrk-loader";
import { Button } from "@/components/ui/button";
import { API_BASE } from "@/lib/api";
import { usePageSearch } from "@/lib/page-search";
import { ListToolbar } from "@/components/filters/ListToolbar";
import { MediaViewer } from "@/components/MediaViewer";
import { ClipsView } from "./ClipsView";
import { DateRangeFilter } from "@/components/filters/DateRangeFilter";
import { StatusFilterTabs } from "@/components/filters/StatusFilterTabs";
import { PaginationBar } from "@/components/filters/PaginationBar";
import { useDateRangeFilter } from "@/lib/useDateRangeFilter";
import { AccessStatusFilter, ACCESS_STATUS_TABS } from "@/lib/statusFilters";
import { resolvePageSize } from "@/lib/pagination";
import {
  RowStatus, STATUS_CONFIG, resolveStatus, isDetectionRow, snapshotUrl, logImageSrc,
} from "@/lib/accessLogDisplay";

/* ── Types ──────────────────────────────────────────────────────────────── */

interface LogRow {
  id:                 number;
  name:               string;
  employee_key?:      string;
  authorized:         number;
  access_status:      string;       // "authorized" | "unauthorized" | "missing"
  confidence:         number;
  gate:               string;
  zone_name?:         string;
  timestamp:          string;
  face_image:         string;       // captured camera snapshot filename
  camera_id:          number | null;
  camera_name:        string | null;
  camera_gate_label:  string | null;
  source?:            string;
}

interface PersonSummary {
  person_key:           string;
  display_name:         string;
  total_entries:        number;
  authorized_entries:   number;
  zone_violations:      number;
  unknown_entries:      number;
  last_entry:           string;
  last_zone:            string;
  zones_visited:        string[];
}

interface CamOption {
  id:         number;
  name:       string;
  gate_label: string;
}

// "fire"/"smoke" are detection events written by fire mode (see vision_mode.py).
// They share access_logs with door events so the operator gets one timeline,
// but they are excluded from access *analytics* on the backend.
type StatusFilter = AccessStatusFilter;
type ViewMode = "events" | "people";

/* ── Status resolution ─────────────────────────────────────────────────────
 * `resolveStatus`, `isDetectionRow`, `STATUS_CONFIG`, `snapshotUrl` and
 * `logImageSrc` now live in `@/lib/accessLogDisplay` so the dashboard's
 * Recent Activity cards render events identically to this page. */

function StatusChip({ status }: { status: RowStatus }) {
  const cfg  = STATUS_CONFIG[status];
  const Icon = cfg.Icon;
  return (
    <span className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-xs font-medium border ${cfg.bg} ${cfg.textColor} ${cfg.border}`}>
      <Icon size={11} strokeWidth={2} />
      {cfg.label}
    </span>
  );
}

/* ── Photo thumbnail ─────────────────────────────────────────────────────── */

function PhotoThumb({ row, onPreview }: { row: LogRow; onPreview?: (src: string) => void }) {
  const status  = resolveStatus(row);
  const cfg     = STATUS_CONFIG[status];
  const thumb   = logImageSrc(row, 128);   // fast list preview
  const full    = logImageSrc(row);        // full quality on click

  const initials = row.name.split(" ").map((w) => w[0] ?? "").slice(0, 2).join("").toUpperCase() || "?";
  const Icon     = cfg.Icon;

  if (thumb) {
    return (
      <button
        type="button"
        onClick={() => onPreview?.(full || thumb)}
        className="block shrink-0 rounded-md overflow-hidden border border-border hover:ring-2 hover:ring-primary/30 transition-shadow"
        title="View snapshot"
      >
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img
          src={thumb}
          alt={row.name}
          loading="lazy"
          decoding="async"
          className="w-12 h-12 sm:w-16 sm:h-16 object-cover bg-accent"
          onError={(e) => {
            (e.target as HTMLImageElement).style.display = "none";
          }}
        />
      </button>
    );
  }

  return (
    <div className={`w-12 h-12 sm:w-16 sm:h-16 rounded-md shrink-0 flex items-center justify-center text-xs font-semibold ${cfg.avatar}`}>
      {/* Detections and unknowns get the icon; only real people get initials. */}
      {status === "missing" || status === "fire" || status === "smoke"
        ? <Icon size={16} strokeWidth={1.5} />
        : initials}
    </div>
  );
}

/* ── Helpers ─────────────────────────────────────────────────────────────── */

function formatTs(ts: string) {
  const d = new Date(ts + "Z");
  return d.toLocaleString("en-US", {
    year: "numeric", month: "short", day: "numeric",
    hour: "2-digit", minute: "2-digit", second: "2-digit",
  });
}

function formatDate(ts: string) {
  const d = new Date(ts + "Z");
  return d.toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric", year: "numeric" });
}

function formatTime(ts: string) {
  const d = new Date(ts + "Z");
  return d.toLocaleTimeString("en-US", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function personDisplayName(p: PersonSummary) {
  if (p.person_key === "unknown") return "Unknown";
  return p.display_name.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
}

function zoneLabel(r: LogRow): string {
  if (r.zone_name) return r.zone_name;
  if (r.camera_name) return r.camera_gate_label || r.gate || "-";
  return r.gate || "-";
}

function cameraLabel(r: LogRow): string {
  if (r.camera_name) return `${r.camera_name} · ${r.camera_gate_label || r.gate}`;
  return r.gate || "-";
}

function exportCSV(rows: LogRow[]) {
  const header = ["ID", "Date", "Time", "Name", "Status", "Source", "Zone", "Gate", "Confidence", "Camera", "Image URL"].join(",") + "\n";
  const lines  = rows.map((r) => {
    const s       = resolveStatus(r);
    const rawName = r.name.toLowerCase().replace(/\s+/g, "_");
    let imageUrl  = "";
    if (r.face_image) {
      imageUrl = snapshotUrl(r.face_image);
    } else if (s !== "missing" && !isDetectionRow(r)) {
      imageUrl = `${API_BASE}/api/faces/${rawName}/photo`;
    }
    return [
      r.id,
      `"${formatDate(r.timestamp)}"`,
      `"${formatTime(r.timestamp)}"`,
      `"${r.name}"`,
      STATUS_CONFIG[s].label,
      `"${r.source === "zkteco" ? "ZKTeco" : "Camera"}"`,
      `"${zoneLabel(r)}"`,
      `"${r.gate}"`,
      r.confidence > 0 ? `${(r.confidence * 100).toFixed(1)}%` : "0%",
      `"${cameraLabel(r)}"`,
      `"${imageUrl}"`,
    ].join(",");
  });
  const csv  = header + lines.join("\n");
  const blob = new Blob([csv], { type: "text/csv" });
  const url  = URL.createObjectURL(blob);
  const a    = document.createElement("a");
  a.href     = url;
  a.download = `access-logs-${new Date().toISOString().slice(0, 10)}.csv`;
  a.click();
  URL.revokeObjectURL(url);
}

/* ── Page ────────────────────────────────────────────────────────────────── */

export default function AccessLogsPage() {
  const { query: search } = usePageSearch();
  const router       = useRouter();
  const pathname     = usePathname();
  const searchParams = useSearchParams();
  const [rows,    setRows]    = useState<LogRow[]>([]);
  const [people,  setPeople]  = useState<PersonSummary[]>([]);
  const [total,   setTotal]   = useState(0);
  const [loading, setLoading] = useState(true);
  const [error,   setError]   = useState<string | null>(null);

  // Deep-link from the dashboard's Recent Activity cards: ?highlight=<id>
  // jumps straight to that event, regardless of the filters/page it would
  // normally live under. Fetched independently of the paginated table below.
  const highlightId = searchParams.get("highlight");
  const [highlightRow, setHighlightRow] = useState<LogRow | null>(null);
  const [highlightError, setHighlightError] = useState(false);

  const dismissHighlight = useCallback(() => {
    const params = new URLSearchParams(searchParams.toString());
    params.delete("highlight");
    const qs = params.toString();
    router.replace(qs ? `${pathname}?${qs}` : pathname, { scroll: false });
    setHighlightRow(null);
    setHighlightError(false);
  }, [pathname, router, searchParams]);

  useEffect(() => {
    if (!highlightId) { setHighlightRow(null); setHighlightError(false); return; }
    let cancelled = false;
    setHighlightError(false);
    (async () => {
      try {
        const res = await fetch(`${API_BASE}/api/access-logs/${highlightId}`);
        if (!res.ok) throw new Error();
        const data = await res.json();
        if (!cancelled) setHighlightRow(data);
      } catch {
        if (!cancelled) { setHighlightRow(null); setHighlightError(true); }
      }
    })();
    return () => { cancelled = true; };
  }, [highlightId]);

  const [section, setSection]   = useState<"logs" | "clips">("logs");
  const [viewMode, setViewMode] = useState<ViewMode>("events");
  const [status,   setStatus]   = useState<StatusFilter>("all");
  const [cameraId, setCameraId] = useState<string>("all");
  const [personKey, setPersonKey] = useState<string>("");
  const [designation, setDesignation] = useState<string>("all");
  const [source, setSource] = useState<string>("all");
  const [designations, setDesignations] = useState<string[]>([]);
  const [cameras,  setCameras]  = useState<CamOption[]>([]);
  const [page,     setPage]     = useState(0);
  const [pageSizeOption, setPageSizeOption] = useState("15");
  const [previewSrc, setPreviewSrc] = useState<string | null>(null);

  const pageSize = resolvePageSize(pageSizeOption);

  const dateFilter = useDateRangeFilter("7d");
  const { range: { start: rangeStart, end: rangeEnd } } = dateFilter;

  useEffect(() => { setPage(0); }, [search]);
  useEffect(() => { setPage(0); }, [rangeStart, rangeEnd]);

  // Load camera options for the filter dropdown
  useEffect(() => {
    (async () => {
      try {
        const res  = await fetch(`${API_BASE}/api/cameras`);
        const data = await res.json();
        setCameras(data.cameras ?? []);
      } catch {}
    })();
  }, []);

  // Load designation options (student/teacher/guard/...) for the filter dropdown
  useEffect(() => {
    (async () => {
      try {
        const res  = await fetch(`${API_BASE}/api/designations`);
        const data = await res.json();
        setDesignations(data.designations ?? []);
      } catch {}
    })();
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const { start, end } = { start: rangeStart, end: rangeEnd };

      if (viewMode === "people") {
        const params = new URLSearchParams({
          limit:  String(pageSize),
          offset: String(page * pageSize),
          search,
        });
        if (start) params.set("start", start);
        if (end)   params.set("end", end);
        const res  = await fetch(`${API_BASE}/api/access-logs/people?${params}`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        setPeople(data.people ?? []);
        setRows([]);
        setTotal(data.total ?? 0);
        return;
      }

      const params = new URLSearchParams({
        limit:  String(pageSize),
        offset: String(page * pageSize),
        status,
        search,
      });
      if (cameraId !== "all") params.set("camera_id", cameraId);
      if (personKey) params.set("person", personKey);
      if (designation !== "all") params.set("designation", designation);
      if (source !== "all") params.set("source", source);
      if (start) params.set("start", start);
      if (end)   params.set("end", end);
      const res  = await fetch(`${API_BASE}/api/access-logs?${params}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      setRows(data.logs  ?? []);
      setPeople([]);
      setTotal(data.total ?? 0);
    } catch (err) {
      setError(String(err));
    } finally {
      setLoading(false);
    }
  }, [page, pageSize, status, search, cameraId, personKey, designation, source, rangeStart, rangeEnd, viewMode]);

  useEffect(() => { load(); }, [load]);

  function handleStatusChange(s: StatusFilter) { setStatus(s); setPage(0); }
  function handleCameraChange(v: string)        { setCameraId(v); setPage(0); }
  function handleDesignationChange(v: string)   { setDesignation(v); setPage(0); }

  function openPersonHistory(key: string) {
    setPersonKey(key);
    setViewMode("events");
    setPage(0);
  }

  function clearPersonFilter() {
    setPersonKey("");
    setPage(0);
  }

  function switchView(mode: ViewMode) {
    setViewMode(mode);
    setPage(0);
    if (mode === "people") setPersonKey("");
  }

  function handlePageSizeChange(value: string) {
    setPageSizeOption(value);
    setPage(0);
  }

  /* Export respects active filters (status + search + camera) */
  async function handleExport() {
    try {
      const params = new URLSearchParams({ limit: "10000", offset: "0", status, search });
      if (cameraId !== "all") params.set("camera_id", cameraId);
      if (personKey) params.set("person", personKey);
      if (designation !== "all") params.set("designation", designation);
      if (source !== "all") params.set("source", source);
      if (rangeStart) params.set("start", rangeStart);
      if (rangeEnd)   params.set("end", rangeEnd);
      const res    = await fetch(`${API_BASE}/api/access-logs?${params}`);
      const data   = await res.json();
      exportCSV(data.logs ?? []);
    } catch {}
  }

  const totalPages = Math.max(1, Math.ceil(total / pageSize));

  const tabBtnClass = (active: boolean) =>
    `flex items-center gap-1.5 px-3 py-2 sm:py-1.5 text-xs font-medium rounded transition-colors whitespace-nowrap ${
      active ? "bg-primary text-primary-foreground" : "text-muted hover:bg-accent"
    }`;

  return (
    <div className="page-shell">
      {/* Header */}
      <div className="page-header">
        <div>
          <h1 className="page-title">Access Logs</h1>
          <p className="page-subtitle">
            {section === "clips"
              ? "Event clips, recorded video of each camera activity window"
              : loading ? "Loading…" : viewMode === "people"
              ? `${total.toLocaleString()} people with access records`
              : `${total.toLocaleString()} total events${personKey ? " for selected person" : ""}`}
          </p>
        </div>
        <div className="flex items-center gap-2 flex-wrap">
          {section === "logs" && (
            <>
              <Button variant="outline" size="sm" onClick={() => load()} className="gap-1.5">
                <RefreshCw size={13} strokeWidth={1.5} />
                Refresh
              </Button>
              <Button variant="outline" size="sm" onClick={handleExport} className="gap-1.5" disabled={total === 0}>
                <Download size={13} strokeWidth={1.5} />
                Export CSV
              </Button>
            </>
          )}
        </div>
      </div>

      {/* View / section toggles */}
      <div className="flex flex-col gap-2 w-fit max-w-full">
        {section === "logs" && (
          <div className="flex items-center gap-1 border border-border rounded-md p-1 w-fit max-w-full overflow-x-auto">
            <button onClick={() => switchView("events")} className={tabBtnClass(viewMode === "events")}>
              <List size={13} strokeWidth={1.5} />
              Event Log
            </button>
            <button onClick={() => switchView("people")} className={tabBtnClass(viewMode === "people")}>
              <Users size={13} strokeWidth={1.5} />
              By Person
            </button>
          </div>
        )}
        <div className="flex items-center gap-1 border border-border rounded-md p-1 w-fit max-w-full overflow-x-auto">
          <button onClick={() => setSection("logs")} className={tabBtnClass(section === "logs")}>
            <ScrollText size={13} strokeWidth={1.5} />
            Logs
          </button>
          <button onClick={() => setSection("clips")} className={tabBtnClass(section === "clips")}>
            <Film size={13} strokeWidth={1.5} />
            Clips
          </button>
        </div>
      </div>

      {section === "clips" ? (
        <ClipsView cameras={cameras} globalSearch={search} />
      ) : (
      <>{/* ── Logs section ─────────────────────────────────────────────── */}

      {highlightId && (
        <div className="rounded-lg border-2 border-primary/40 bg-primary/5 p-3 sm:p-4 relative">
          <button
            type="button"
            onClick={dismissHighlight}
            className="absolute top-2.5 right-2.5 p-1 rounded-md text-muted hover:text-foreground hover:bg-accent transition-colors"
            title="Dismiss"
          >
            <X size={14} />
          </button>
          <p className="text-[11px] font-semibold text-primary uppercase tracking-wide mb-2">
            Jumped from Dashboard
          </p>
          {highlightRow ? (
            <div className="flex items-center gap-3 sm:gap-4 pr-6">
              <PhotoThumb row={highlightRow} onPreview={setPreviewSrc} />
              <div className="min-w-0 flex-1">
                <p className="font-medium text-foreground truncate">{highlightRow.name}</p>
                <p className="text-xs text-muted mt-0.5">
                  {formatTs(highlightRow.timestamp)} · {zoneLabel(highlightRow)} · {cameraLabel(highlightRow)}
                </p>
              </div>
              <StatusChip status={resolveStatus(highlightRow)} />
            </div>
          ) : highlightError ? (
            <p className="text-sm text-muted">This event could not be found (it may have been pruned).</p>
          ) : (
            <PageLoading className="h-16" />
          )}
        </div>
      )}

      {personKey && viewMode === "events" && (
        <div className="flex items-center justify-between gap-2 px-3 py-2 rounded-md bg-primary/5 border border-primary/15">
          <p className="text-xs sm:text-sm text-foreground">
            Showing entry history for{" "}
            <span className="font-semibold text-primary">
              {personKey === "unknown" ? "Unknown" : personKey.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase())}
            </span>
          </p>
          <Button variant="outline" size="sm" className="h-7 text-xs shrink-0" onClick={clearPersonFilter}>
            Clear filter
          </Button>
        </div>
      )}

      {/* Filters */}
      <div className="flex flex-col sm:flex-row sm:items-center gap-3 flex-wrap">
        <StatusFilterTabs
          value={status}
          options={ACCESS_STATUS_TABS}
          onChange={handleStatusChange}
          disabled={viewMode === "people"}
        />

        {/* Camera / Zone filter */}
        <select
          value={cameraId}
          onChange={(e) => handleCameraChange(e.target.value)}
          className="h-8 text-xs font-medium border border-border rounded-md bg-card px-2.5 text-foreground hover:bg-accent focus:outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary transition-colors"
        >
          <option value="all">All Cameras</option>
          {cameras.map((c) => (
            <option key={c.id} value={String(c.id)}>
              {c.name} · {c.gate_label}
            </option>
          ))}
        </select>

        <select
          value={source}
          onChange={(e) => { setSource(e.target.value); setPage(0); }}
          disabled={viewMode === "people"}
          className="h-8 text-xs font-medium border border-border rounded-md bg-card px-2.5 text-foreground hover:bg-accent focus:outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary transition-colors disabled:opacity-40"
        >
          <option value="all">All sources</option>
          <option value="camera">Camera</option>
          <option value="zkteco">ZKTeco</option>
        </select>

        {/* Role / designation filter */}
        {designations.length > 0 && (
          <select
            value={designation}
            onChange={(e) => handleDesignationChange(e.target.value)}
            disabled={viewMode === "people"}
            className="h-8 text-xs font-medium border border-border rounded-md bg-card px-2.5 text-foreground hover:bg-accent focus:outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary transition-colors disabled:opacity-40"
          >
            <option value="all">All Roles</option>
            {designations.map((d) => (
              <option key={d} value={d}>{d}</option>
            ))}
          </select>
        )}

        <DateRangeFilter
          mode={dateFilter.mode}
          fields={dateFilter.fields}
          onModeChange={(m) => { dateFilter.setMode(m); setPage(0); }}
          onFieldChange={(k, v) => { dateFilter.setField(k, v); setPage(0); }}
        />

        <span className="text-xs text-muted flex items-center gap-1">
          <Filter size={12} />
          {loading ? "…" : `${(viewMode === "people" ? people.length : rows.length)} of ${total.toLocaleString()}`}
        </span>

      </div>

      <ListToolbar
        placeholder="Search by name or gate…"
        pageSize={pageSizeOption}
        pageSizeId="log-page-size"
        onPageSizeChange={handlePageSizeChange}
      />

      {/* Error */}
      {error && (
        <div className="bg-destructive/10 border border-destructive/20 text-destructive text-sm px-4 py-3 rounded-md">
          Cannot reach backend. Is it running? ({error})
        </div>
      )}

      {/* Table */}
      <div className="bg-card rounded-lg border border-border shadow-card overflow-hidden">
        {total > 0 && (
          <div className="px-4 py-2.5 border-b border-border bg-accent/40">
            <PaginationBar
              page={page}
              totalPages={totalPages}
              onPageChange={setPage}
              summary={
                pageSizeOption === "all"
                  ? `Showing all ${total.toLocaleString()} entries`
                  : `Showing ${page * pageSize + 1}–${Math.min((page + 1) * pageSize, total)} of ${total.toLocaleString()}${totalPages > 1 ? ` · Page ${page + 1} of ${totalPages}` : ""}`
              }
            />
          </div>
        )}
        <div className="table-scroll">
          {viewMode === "people" ? (
          <table className="w-full text-sm min-w-[680px]">
            <thead>
              <tr className="bg-accent/70 border-b border-border">
                <th className="h-9 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Person</th>
                <th className="h-9 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Total Entries</th>
                <th className="h-9 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Authorized</th>
                <th className="h-9 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Last Entry</th>
                <th className="h-9 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Last Zone</th>
                <th className="h-9 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Zones Visited</th>
                <th className="h-9 px-4 text-right text-xs font-semibold text-muted uppercase tracking-wide">History</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr><td colSpan={7}><PageLoading /></td></tr>
              ) : people.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-4 py-12 text-center text-sm text-muted">
                    No people match the current filter.
                  </td>
                </tr>
              ) : (
                people.map((p) => (
                  <tr key={p.person_key} className="border-b border-border last:border-0 hover:bg-accent transition-colors">
                    <td className="px-4 py-3">
                      <span className="font-medium text-foreground">{personDisplayName(p)}</span>
                      {p.person_key !== "unknown" && (
                        <p className="text-[10px] text-muted font-mono mt-0.5">{p.person_key}</p>
                      )}
                    </td>
                    <td className="px-4 py-3 font-mono text-xs">{p.total_entries}</td>
                    <td className="px-4 py-3">
                      <span className="text-success font-medium text-xs">{p.authorized_entries}</span>
                      {p.zone_violations > 0 && (
                        <span className="text-warning text-[10px] ml-2">· {p.zone_violations} violations</span>
                      )}
                    </td>
                    <td className="px-4 py-3">
                      <div className="text-xs text-foreground">{formatDate(p.last_entry)}</div>
                      <div className="font-mono text-[11px] text-muted">{formatTime(p.last_entry)}</div>
                    </td>
                    <td className="px-4 py-3 text-xs text-foreground">{p.last_zone || "-"}</td>
                    <td className="px-4 py-3 text-xs text-muted max-w-[180px] truncate" title={p.zones_visited.join(", ")}>
                      {p.zones_visited.length ? p.zones_visited.join(", ") : "-"}
                    </td>
                    <td className="px-4 py-3 text-right">
                      <Button
                        variant="outline"
                        size="sm"
                        className="h-7 text-xs gap-1"
                        onClick={() => openPersonHistory(p.person_key)}
                      >
                        View <ChevronRight size={12} />
                      </Button>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
          ) : (
          <table className="w-full text-sm min-w-[860px]">
          <thead>
            <tr className="bg-accent/70 border-b border-border">
              <th className="h-9 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide w-12">Photo</th>
              <th className="h-9 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Date</th>
              <th className="h-9 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Entry Time</th>
              <th className="h-9 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Person</th>
              <th className="h-9 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Zone</th>
              <th className="h-9 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Gate / Camera</th>
              <th className="h-9 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Source</th>
              <th className="h-9 px-4 text-right text-xs font-semibold text-muted uppercase tracking-wide">Confidence</th>
              <th className="h-9 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Result</th>
            </tr>
          </thead>
          <tbody>
            {loading ? (
              <tr><td colSpan={9}><PageLoading /></td></tr>
            ) : rows.length === 0 ? (
              <tr>
                <td colSpan={9} className="px-4 py-12 text-center text-sm text-muted">
                  No access events match the current filter.
                </td>
              </tr>
            ) : (
              rows.map((row) => {
                const s   = resolveStatus(row);
                const cfg = STATUS_CONFIG[s];
                return (
                  <tr key={row.id} className="border-b border-border last:border-0 hover:bg-accent transition-colors">
                    <td className="px-4 py-2.5">
                      <PhotoThumb row={row} onPreview={setPreviewSrc} />
                    </td>
                    <td className="px-4 py-2.5 text-xs text-foreground">{formatDate(row.timestamp)}</td>
                    <td className="px-4 py-2.5">
                      <span className="font-mono text-xs text-muted">{formatTime(row.timestamp)}</span>
                    </td>
                    <td className="px-4 py-2.5">
                      <button
                        type="button"
                        onClick={() => openPersonHistory(row.employee_key || row.name.toLowerCase().replace(/\s+/g, "_"))}
                        className={`font-medium hover:underline ${cfg.textColor}`}
                      >
                        {row.name}
                      </button>
                    </td>
                    <td className="px-4 py-2.5 text-xs text-foreground">{zoneLabel(row)}</td>
                    <td className="px-4 py-2.5">
                      {row.camera_name ? (
                        <div className="leading-tight">
                          <p className="text-foreground text-sm">{row.camera_name}</p>
                          <p className="text-[11px] text-muted">{row.camera_gate_label || row.gate}</p>
                        </div>
                      ) : (
                        <span className="text-foreground text-xs">{row.gate}</span>
                      )}
                    </td>
                    <td className="px-4 py-2.5 text-xs">
                      {row.source === "zkteco" ? "ZKTeco" : "Camera"}
                    </td>
                    <td className="px-4 py-2.5 text-right">
                      <span className="font-mono text-xs text-muted">
                        {row.confidence > 0 ? `${(row.confidence * 100).toFixed(1)}%` : "-"}
                      </span>
                    </td>
                    <td className="px-4 py-2.5">
                      <StatusChip status={s} />
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
          )}
        </div>
        {total > 0 && (
          <div className="px-4 py-2.5 border-t border-border bg-accent/40">
            <PaginationBar
              page={page}
              totalPages={totalPages}
              onPageChange={setPage}
              summary={
                pageSizeOption === "all"
                  ? `Showing all ${total.toLocaleString()} entries`
                  : `Showing ${page * pageSize + 1}–${Math.min((page + 1) * pageSize, total)} of ${total.toLocaleString()}${totalPages > 1 ? ` · Page ${page + 1} of ${totalPages}` : ""}`
              }
            />
          </div>
        )}
      </div>

      {/* Snapshot preview */}
      <MediaViewer
        src={previewSrc}
        onClose={() => setPreviewSrc(null)}
        title="Access event snapshot"
        downloadName={`snapshot-${new Date().toISOString().slice(0, 10)}`}
      />

      </>
      )}
    </div>
  );
}
