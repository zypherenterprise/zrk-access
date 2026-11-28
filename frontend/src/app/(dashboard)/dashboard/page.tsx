"use client";

import { useState, useEffect, useCallback, useMemo } from "react";
import {
  AreaChart, Area, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer,
} from "recharts";
import { Users, Activity, Camera, AlertTriangle, ArrowUpRight, RefreshCw, Download, Play } from "lucide-react";
import { PageLoading } from "@/components/ui/zrk-loader";
import { StatCard } from "@/components/ui/StatCard";
import { Card, CardHeader, CardTitle, CardContent } from "@/components/ui/card";
import { MediaViewer } from "@/components/MediaViewer";
import { API_BASE } from "@/lib/api";
import { usePageSearch } from "@/lib/page-search";
import {
  AccessLogRowLike, resolveStatus, STATUS_CONFIG, logImageSrc, clipMediaUrl, isAlertStatus, timeAgo,
  hazardChips,
} from "@/lib/accessLogDisplay";

/* ── Types ─────────────────────────────────────────────────────────────── */

interface Stats {
  enrolled_count:  number;
  events_today:    number;
  active_cameras:  number;
  total_cameras:   number;
  open_alerts:     number;
}

interface LogRow extends AccessLogRowLike {
  id:            number;
  confidence:    number;
  gate:          string;
  zone_name?:    string;
  timestamp:     string;
}

interface RangeSummary {
  total:          number;
  authorized:     number;
  unauthorized:   number;
  missing:        number;
  unique_people?: number;
}

interface Bucket {
  bucket:       string;   // UTC "YYYY-MM-DD HH:MM:SS" (bucket start)
  events:       number;
  authorized:   number;
  unauthorized: number;
  missing:      number;
}

/* ── Helpers ────────────────────────────────────────────────────────────── */

function toUtcSql(d: Date): string {
  return d.toISOString().slice(0, 19).replace("T", " ");
}

/** Local Date parsed from a UTC "YYYY-MM-DD HH:MM:SS" bucket string. */
function bucketDate(bucket: string): Date {
  return new Date(`${bucket.replace(" ", "T")}Z`);
}

/** Bucket width (minutes) that keeps a range's point count readable, fine
 *  enough that "every endpoint" is visible, coarse enough not to overplot. */
function bucketMinutesForHours(hours: number): number {
  if (hours <= 2)        return 5;
  if (hours <= 12)       return 15;
  if (hours <= 48)       return 60;
  if (hours <= 24 * 10)  return 180;
  return 1440;
}

/** X-axis tick label, granularity-aware so short ranges show times and long
 *  ranges show dates, matching whatever bucket width is actually active. */
function bucketLabel(bucket: string, bucketMinutes: number): string {
  const d = bucketDate(bucket);
  if (bucketMinutes >= 24 * 60) {
    return d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
  }
  return d.toLocaleTimeString("en-US", { hour: "2-digit", minute: "2-digit" });
}

function bucketFullLabel(bucket: string): string {
  const d = bucketDate(bucket);
  return d.toLocaleString("en-US", {
    month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
  });
}

type RangeKey = "1h" | "6h" | "24h" | "7d" | "30d" | "custom";

const QUICK_RANGES: { key: RangeKey; label: string; hours: number }[] = [
  { key: "1h",  label: "1H",  hours: 1 },
  { key: "6h",  label: "6H",  hours: 6 },
  { key: "24h", label: "24H", hours: 24 },
  { key: "7d",  label: "7D",  hours: 24 * 7 },
  { key: "30d", label: "30D", hours: 24 * 30 },
];

function computeRange(
  key: RangeKey, customStart: string, customEnd: string,
): { start: string; end: string; hours: number } {
  const now = new Date();
  if (key === "custom") {
    if (!customStart) return { start: "", end: "", hours: 24 };
    const s = new Date(customStart);
    const e = customEnd ? new Date(customEnd) : now;
    if (Number.isNaN(s.getTime())) return { start: "", end: "", hours: 24 };
    return {
      start: toUtcSql(s),
      end:   toUtcSql(e),
      hours: Math.max(0.25, (e.getTime() - s.getTime()) / 3_600_000),
    };
  }
  const preset = QUICK_RANGES.find((r) => r.key === key) ?? QUICK_RANGES[2];
  const s = new Date(now.getTime() - preset.hours * 3_600_000);
  return { start: toUtcSql(s), end: toUtcSql(now), hours: preset.hours };
}

function downloadChartCSV(buckets: Bucket[]) {
  const header = ["Time", "Total Events", "Authorized", "Zone Violations", "Unknown"].join(",") + "\n";
  const lines = buckets.map((b) => [
    `"${bucketFullLabel(b.bucket)}"`, b.events, b.authorized, b.unauthorized, b.missing,
  ].join(","));
  const csv  = header + lines.join("\n");
  const blob = new Blob([csv], { type: "text/csv" });
  const url  = URL.createObjectURL(blob);
  const a    = document.createElement("a");
  a.href     = url;
  a.download = `access-analytics-${new Date().toISOString().slice(0, 10)}.csv`;
  a.click();
  URL.revokeObjectURL(url);
}

/* ── Chart tooltip ─────────────────────────────────────────────────────── */

function ChartTooltip({ active, payload }: any) {
  if (!active || !payload?.length) return null;
  const p = payload[0].payload as { fullLabel: string; events: number; authorized: number; unauthorized: number; missing: number };
  return (
    <div className="rounded-md border border-border bg-card px-3 py-2 shadow-lg text-xs">
      <p className="font-medium text-foreground mb-1">{p.fullLabel}</p>
      <p className="text-muted">Total: <span className="text-foreground font-medium">{p.events}</span></p>
      <p className="text-success">Authorized: <span className="font-medium">{p.authorized}</span></p>
      <p className="text-warning">Zone violations: <span className="font-medium">{p.unauthorized}</span></p>
      <p className="text-destructive">Unknown: <span className="font-medium">{p.missing}</span></p>
    </div>
  );
}

/* ── Recent activity card ─────────────────────────────────────────────── */

function ActivityCard({ row, onPlayClip }: { row: LogRow; onPlayClip: (row: LogRow) => void }) {
  const status = resolveStatus(row);
  const cfg    = STATUS_CONFIG[status];
  const alert  = isAlertStatus(status);
  const isPersonless = status === "missing" || status === "fire" || status === "smoke";
  const initials = row.name.split(" ").map((w) => w[0] ?? "").slice(0, 2).join("").toUpperCase() || "?";

  // Prefer the event's own clip (what actually happened, in motion) over the
  // still snapshot, only present when database.py resolved a READY clip, so
  // it's always safe to play. Falls back to the still image for older events
  // recorded before clip capture existed, or if the clip never finished.
  const hasClip = Boolean(row.clip_path);
  const thumb = hasClip
    ? (row.clip_poster ? clipMediaUrl(row.clip_poster, 240) : null)
    : logImageSrc(row, 240);

  const alertBadge = alert && (
    <span className="absolute top-1.5 right-1.5 px-1.5 py-0.5 rounded text-[10px] font-bold bg-destructive text-white tracking-wide shadow z-10">
      ALERT
    </span>
  );

  // Deliberately distinct from ALERT above: ALERT means the DOOR refused
  // someone, a hazard flag means something dangerous may be IN FRAME. They
  // co-occur often and mean different things, so they must not be merged.
  const flags = row.flags ?? [];
  const flagged = flags.length > 0;

  return (
    <div className={`group rounded-lg border bg-card overflow-hidden hover:shadow-card transition-all ${
      flagged
        ? "border-destructive/50 ring-1 ring-destructive/25 hover:border-destructive"
        : "border-border hover:border-primary/40"
    }`}>
      {hasClip ? (
        <button
          type="button"
          onClick={() => onPlayClip(row)}
          className="relative aspect-[4/3] bg-accent overflow-hidden block w-full"
          aria-label={`Play clip: ${row.name}`}
        >
          {thumb && (
            // eslint-disable-next-line @next/next/no-img-element
            <img
              src={thumb}
              alt={row.name}
              loading="lazy"
              decoding="async"
              className="w-full h-full object-cover group-hover:scale-[1.03] transition-transform duration-200"
              onError={(e) => { (e.target as HTMLImageElement).style.display = "none"; }}
            />
          )}
          <span className="absolute inset-0 flex items-center justify-center bg-black/0 group-hover:bg-black/25 transition-colors">
            <span className="w-9 h-9 rounded-full bg-black/55 flex items-center justify-center">
              <Play size={16} className="text-white ml-0.5" />
            </span>
          </span>
          {row.clip_duration_ms ? (
            <span className="absolute bottom-1.5 right-1.5 bg-black/65 text-white text-[10px] px-1.5 py-0.5 rounded z-10">
              {(row.clip_duration_ms / 1000).toFixed(1)}s
            </span>
          ) : null}
          {alertBadge}
        </button>
      ) : (
        <a href={`/access-logs?highlight=${row.id}`} className="relative aspect-[4/3] bg-accent overflow-hidden block w-full">
          {thumb ? (
            // eslint-disable-next-line @next/next/no-img-element
            <img
              src={thumb}
              alt={row.name}
              loading="lazy"
              decoding="async"
              className="w-full h-full object-cover group-hover:scale-[1.03] transition-transform duration-200"
              onError={(e) => { (e.target as HTMLImageElement).style.display = "none"; }}
            />
          ) : (
            <div className={`w-full h-full flex items-center justify-center ${cfg.avatar}`}>
              {isPersonless
                ? <cfg.Icon size={28} strokeWidth={1.5} />
                : <span className="text-xl font-bold">{initials}</span>}
            </div>
          )}
          {alertBadge}
        </a>
      )}
      <a href={`/access-logs?highlight=${row.id}`} className="block p-2.5 hover:bg-accent/40 transition-colors">
        <p className="text-sm font-semibold text-foreground truncate" title={row.name}>{row.name}</p>
        <p className={`text-[10px] font-semibold uppercase tracking-wide mt-1 ${cfg.textColor}`}>{cfg.label}</p>
        {flagged && <div className="mt-1.5">{hazardChips(flags, true)}</div>}
        <p className="text-[11px] text-muted mt-1">{timeAgo(row.timestamp)}</p>
      </a>
    </div>
  );
}

/* ── Page ──────────────────────────────────────────────────────────────── */

export default function DashboardPage() {
  const { query: searchQuery } = usePageSearch();
  const [stats,     setStats]     = useState<Stats | null>(null);
  const [activity,  setActivity]  = useState<LogRow[]>([]);
  const [loading,   setLoading]   = useState(true);
  const [lastFetch, setLastFetch] = useState<Date | null>(null);
  const [playClip,  setPlayClip]  = useState<LogRow | null>(null);

  // Analytics range
  const [rangeKey,     setRangeKey]     = useState<RangeKey>("24h");
  const [customStart,  setCustomStart]  = useState("");
  const [customEnd,    setCustomEnd]    = useState("");
  const [buckets,      setBuckets]      = useState<Bucket[]>([]);
  const [rangeSummary, setRangeSummary] = useState<RangeSummary | null>(null);
  const [bucketMinutes, setBucketMinutes] = useState(60);

  const load = useCallback(async () => {
    try {
      const [s, a] = await Promise.all([
        fetch(`${API_BASE}/api/stats`).then((r) => r.json()),
        fetch(`${API_BASE}/api/access-logs?limit=8`).then((r) => r.json()),
      ]);
      setStats(s);
      setActivity(a.logs ?? []);
      setLastFetch(new Date());
    } catch (err) {
      console.error("Dashboard fetch failed:", err);
    } finally {
      setLoading(false);
    }
  }, []);

  const loadAnalytics = useCallback(async () => {
    const { start, end, hours } = computeRange(rangeKey, customStart, customEnd);
    if (!start) { setBuckets([]); setRangeSummary(null); return; }
    const mins = bucketMinutesForHours(hours);
    setBucketMinutes(mins);
    try {
      const params = new URLSearchParams({ start, end, bucket_minutes: String(mins) });
      const sumParams = new URLSearchParams({ start, end });
      const [c, s] = await Promise.all([
        fetch(`${API_BASE}/api/access-logs/chart?${params}`).then((r) => r.json()),
        fetch(`${API_BASE}/api/access-logs/summary?${sumParams}`).then((r) => r.json()),
      ]);
      setBuckets(c.data ?? []);
      setRangeSummary(s);
    } catch (err) {
      console.error("Analytics fetch failed:", err);
    }
  }, [rangeKey, customStart, customEnd]);

  useEffect(() => {
    load();
    const id = setInterval(load, 30_000);
    return () => clearInterval(id);
  }, [load]);

  useEffect(() => {
    loadAnalytics();
    const id = setInterval(loadAnalytics, 30_000);
    return () => clearInterval(id);
  }, [loadAnalytics]);

  const chart = useMemo(
    () => buckets.map((b) => ({
      date:      bucketLabel(b.bucket, bucketMinutes),
      fullLabel: bucketFullLabel(b.bucket),
      events:       b.events,
      authorized:   b.authorized,
      unauthorized: b.unauthorized,
      missing:      b.missing,
    })),
    [buckets, bucketMinutes],
  );

  const summary = rangeSummary ?? { total: 0, authorized: 0, unauthorized: 0, missing: 0 };
  const uniquePeople = rangeSummary?.unique_people ?? 0;

  const filteredActivity = activity.filter((row) => {
    if (!searchQuery) return true;
    const q = searchQuery.toLowerCase();
    return (
      row.name.toLowerCase().includes(q)
      || (row.gate ?? "").toLowerCase().includes(q)
      || (row.zone_name ?? "").toLowerCase().includes(q)
    );
  });

  const today = new Date().toLocaleDateString("en-US", {
    weekday: "short", month: "short", day: "numeric", year: "numeric",
  });

  return (
    <div className="page-shell">
      {/* Header */}
      <div className="page-header">
        <div>
          <h1 className="page-title">Dashboard</h1>
          <p className="page-subtitle">System overview: {today}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2 sm:gap-3">
          {lastFetch && (
            <span className="text-xs text-muted">
              Updated {lastFetch.toLocaleTimeString("en-US", { hour: "2-digit", minute: "2-digit", second: "2-digit" })}
            </span>
          )}
          <button
            onClick={load}
            className="flex items-center gap-1.5 text-xs font-medium text-muted hover:text-foreground transition-colors"
          >
            <RefreshCw size={12} strokeWidth={1.5} />
            Refresh
          </button>
          <a
            href="/monitor"
            className="inline-flex items-center gap-1.5 text-xs font-medium text-primary hover:underline"
          >
            Live Monitor <ArrowUpRight size={13} />
          </a>
        </div>
      </div>

      {/* Stat Cards */}
      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4">
        <StatCard
          title="Enrolled Employees"
          value={loading ? "-" : (stats?.enrolled_count ?? 0)}
          icon={Users}
          iconBg="bg-primary-light"
          iconColor="text-primary"
        />
        <StatCard
          title="Access Events Today"
          value={loading ? "-" : (stats?.events_today ?? 0)}
          icon={Activity}
          iconBg="bg-success/10"
          iconColor="text-success"
          trend={chart.slice(-10).map((p) => ({ v: p.events }))}
        />
        <StatCard
          title="Active Cameras"
          value={loading ? "-" : `${stats?.active_cameras ?? 0} / ${stats?.total_cameras ?? 0}`}
          icon={Camera}
          iconBg="bg-primary-light"
          iconColor="text-primary"
        />
        <StatCard
          title="Open Alerts"
          value={loading ? "-" : (stats?.open_alerts ?? 0)}
          icon={AlertTriangle}
          iconBg="bg-warning/10"
          iconColor="text-warning"
          delta={(stats?.open_alerts ?? 0) > 0 ? `${stats?.open_alerts} require review` : undefined}
          deltaPositive={false}
        />
      </div>

      {/* Analytics */}
      <Card>
        <CardHeader>
          <div className="flex items-center justify-between gap-3 flex-wrap">
            <CardTitle>Access Analytics</CardTitle>
            <div className="flex items-center gap-1.5 flex-wrap">
              <div className="flex items-center gap-1 border border-border rounded-md p-0.5">
                {QUICK_RANGES.map((r) => (
                  <button
                    key={r.key}
                    onClick={() => setRangeKey(r.key)}
                    className={`px-2.5 h-7 text-xs font-semibold rounded transition-colors ${
                      rangeKey === r.key ? "bg-primary text-primary-foreground" : "text-muted hover:bg-accent hover:text-foreground"
                    }`}
                  >
                    {r.label}
                  </button>
                ))}
                <button
                  onClick={() => setRangeKey("custom")}
                  className={`px-2.5 h-7 text-xs font-semibold rounded transition-colors ${
                    rangeKey === "custom" ? "bg-primary text-primary-foreground" : "text-muted hover:bg-accent hover:text-foreground"
                  }`}
                >
                  Custom
                </button>
              </div>
              <button
                onClick={() => downloadChartCSV(buckets)}
                disabled={buckets.length === 0}
                title="Download chart data as CSV"
                className="w-7 h-7 flex items-center justify-center rounded-md border border-border text-muted hover:bg-accent hover:text-foreground transition-colors disabled:opacity-40 disabled:pointer-events-none"
              >
                <Download size={13} strokeWidth={1.5} />
              </button>
            </div>
          </div>
          {rangeKey === "custom" && (
            <div className="flex items-center gap-2 flex-wrap mt-3">
              <label className="text-xs text-muted">From</label>
              <input
                type="datetime-local"
                value={customStart}
                onChange={(e) => setCustomStart(e.target.value)}
                className="h-8 text-xs border border-border rounded-md bg-card px-2.5 text-foreground focus:outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary"
              />
              <label className="text-xs text-muted">To</label>
              <input
                type="datetime-local"
                value={customEnd}
                onChange={(e) => setCustomEnd(e.target.value)}
                className="h-8 text-xs border border-border rounded-md bg-card px-2.5 text-foreground focus:outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary"
              />
            </div>
          )}
        </CardHeader>
        <CardContent>
          {/* Summary strip for the selected range */}
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-2 sm:gap-3 mb-5">
            <div className="rounded-md border border-border bg-accent/50 px-2.5 sm:px-3 py-2 sm:py-2.5">
              <p className="text-[10px] sm:text-[11px] text-muted font-medium">Total Events</p>
              <p className="text-base sm:text-lg font-semibold text-foreground">{summary.total.toLocaleString()}</p>
            </div>
            <div className="rounded-md border border-primary/20 bg-primary/5 px-2.5 sm:px-3 py-2 sm:py-2.5">
              <p className="text-[10px] sm:text-[11px] text-muted font-medium">People Entered</p>
              <p className="text-base sm:text-lg font-semibold text-primary">{uniquePeople.toLocaleString()}</p>
            </div>
            <div className="rounded-md border border-success/20 bg-success/5 px-2.5 sm:px-3 py-2 sm:py-2.5">
              <p className="text-[10px] sm:text-[11px] text-muted font-medium">Authorized</p>
              <p className="text-base sm:text-lg font-semibold text-success">{summary.authorized.toLocaleString()}</p>
            </div>
            <div className="rounded-md border border-warning/20 bg-warning/5 px-2.5 sm:px-3 py-2 sm:py-2.5">
              <p className="text-[10px] sm:text-[11px] text-muted font-medium">Zone Violations</p>
              <p className="text-base sm:text-lg font-semibold text-warning">{summary.unauthorized.toLocaleString()}</p>
            </div>
            <div className="rounded-md border border-destructive/20 bg-destructive/5 px-2.5 sm:px-3 py-2 sm:py-2.5">
              <p className="text-[10px] sm:text-[11px] text-muted font-medium">Unknown</p>
              <p className="text-base sm:text-lg font-semibold text-destructive">{summary.missing.toLocaleString()}</p>
            </div>
          </div>

          {chart.length === 0 ? (
            <div className="h-[180px] sm:h-[240px] flex items-center justify-center text-muted text-sm">
              No access data for this period. Try a wider range.
            </div>
          ) : (
            <div className="h-[220px] sm:h-[280px] text-primary">
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={chart} margin={{ top: 4, right: 8, left: 0, bottom: 20 }}>
                <defs>
                  <linearGradient id="chartGrad" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%"   stopColor="currentColor" stopOpacity={0.15} />
                    <stop offset="100%" stopColor="currentColor" stopOpacity={0} />
                  </linearGradient>
                </defs>
                <CartesianGrid strokeDasharray="3 3" stroke="hsl(var(--border))" vertical={false} />
                <XAxis
                  dataKey="date"
                  tick={{ fontSize: 11, fill: "hsl(var(--muted))" }}
                  axisLine={false}
                  tickLine={false}
                  interval="preserveStartEnd"
                  minTickGap={28}
                  label={{ value: "Time", position: "insideBottom", offset: -8, fontSize: 11, fill: "hsl(var(--muted))" }}
                />
                <YAxis
                  tick={{ fontSize: 11, fill: "hsl(var(--muted))" }}
                  axisLine={false}
                  tickLine={false}
                  allowDecimals={false}
                  label={{ value: "Events", angle: -90, position: "insideLeft", fontSize: 11, fill: "hsl(var(--muted))" }}
                />
                <Tooltip content={<ChartTooltip />} cursor={{ stroke: "hsl(var(--border))", strokeWidth: 1 }} />
                <Area
                  type="monotone" dataKey="events" name="Events"
                  stroke="currentColor" strokeWidth={2}
                  fill="url(#chartGrad)"
                  dot={{ r: 2, strokeWidth: 0, fill: "currentColor" }}
                  activeDot={{ r: 4 }}
                />
              </AreaChart>
            </ResponsiveContainer>
            </div>
          )}
        </CardContent>
      </Card>

      {/* Recent Activity */}
      <div>
        <div className="flex items-center justify-between mb-3">
          <h2 className="text-sm font-semibold text-foreground">Recent Activity</h2>
          <a href="/access-logs" className="text-xs text-primary hover:underline">
            View all →
          </a>
        </div>

        {filteredActivity.length === 0 && !loading ? (
          <div className="bg-card rounded-lg border border-border shadow-card p-8 text-center">
            <p className="text-sm text-muted">
              {searchQuery ? `No recent events match "${searchQuery}".` : "No access events recorded yet."}
            </p>
            <p className="text-xs text-muted mt-1">
              Events will appear here once the camera recognises a face.
            </p>
          </div>
        ) : (
          <div className={loading ? "" : "grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-4 gap-3"}>
            {loading
              ? <PageLoading />
              : filteredActivity.map((row) => (
                  <ActivityCard key={row.id} row={row} onPlayClip={setPlayClip} />
                ))}
          </div>
        )}
      </div>

      <MediaViewer
        src={playClip?.clip_path ? clipMediaUrl(playClip.clip_path) : null}
        onClose={() => setPlayClip(null)}
        title={playClip ? `${playClip.name} · ${timeAgo(playClip.timestamp)}` : undefined}
        downloadName={playClip ? `clip-log-${playClip.id}` : "clip"}
        mediaType="video"
      />
    </div>
  );
}
