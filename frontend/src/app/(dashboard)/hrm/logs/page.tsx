"use client";

import { PageLoading } from "@/components/ui/zrk-loader";
import { useCallback, useEffect, useState } from "react";
import { ScrollText, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { API_BASE } from "@/lib/api";
import { LIVE_FETCH } from "@/lib/live-fetch";
import { usePageSearch } from "@/lib/page-search";
import { ListToolbar } from "@/components/filters/ListToolbar";
import { StatusFilterTabs } from "@/components/filters/StatusFilterTabs";
import { PaginationBar } from "@/components/filters/PaginationBar";
import { resolvePageSize } from "@/lib/pagination";
import { HrmAttendanceTabs } from "@/components/HrmMergedTabs";

interface Zone { id: number; name: string; }
interface DeviceOpt { id: number; serial?: string; zone?: string | null; }
interface PunchRow {
  id: number;
  decision: "entered" | "unknown";
  name: string;
  safe_name: string;
  employee_code: string;
  device_pin: string;
  raw_pin: string;
  method: string;
  punched_at: string;
  punched_at_local?: string;
  device_serial: string;
  lan_ip?: string | null;
  zone: string;
  photo_url?: string;
}

const DECISIONS = [
  { value: "all", label: "All" },
  { value: "entered", label: "Entered" },
  { value: "unknown", label: "Unknown PIN" },
] as const;

function todayISO(): string {
  const d = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function fmtWhen(iso: string): string {
  const d = new Date(iso.endsWith("Z") ? iso : `${iso}Z`);
  if (Number.isNaN(d.getTime())) return iso || "-";
  return d.toLocaleString([], {
    timeZone: "Asia/Karachi",
    year: "numeric", month: "short", day: "numeric",
    hour: "2-digit", minute: "2-digit", second: "2-digit",
  });
}

export default function HrmPunchLogsPage() {
  const { query: search } = usePageSearch();
  const [zones, setZones] = useState<Zone[]>([]);
  const [devices, setDevices] = useState<DeviceOpt[]>([]);
  const [zoneId, setZoneId] = useState("");
  const [deviceId, setDeviceId] = useState("");
  const [dateFrom, setDateFrom] = useState(todayISO);
  const [dateTo, setDateTo] = useState(todayISO);
  const [decision, setDecision] = useState<(typeof DECISIONS)[number]["value"]>("all");
  const [page, setPage] = useState(0);
  const [pageSizeOpt, setPageSizeOpt] = useState("25");
  const [rows, setRows] = useState<PunchRow[]>([]);
  const [total, setTotal] = useState(0);
  const [counts, setCounts] = useState({ all: 0, entered: 0, unknown: 0 });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetch(`${API_BASE}/api/zones`, LIVE_FETCH)
      .then((r) => r.json())
      .then((d) => setZones(d.zones ?? []))
      .catch(() => setZones([]));
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    const limit = resolvePageSize(pageSizeOpt);
    const params = new URLSearchParams({
      page: String(page),
      page_size: String(limit),
    });
    if (search.trim()) params.set("q", search.trim());
    if (decision !== "all") params.set("decision", decision);
    if (zoneId) params.set("zone_id", zoneId);
    if (deviceId) params.set("device_id", deviceId);
    if (dateFrom) params.set("date_from", dateFrom);
    if (dateTo) params.set("date_to", dateTo);
    try {
      const r = await fetch(`${API_BASE}/api/hrm/punches?${params}`, LIVE_FETCH);
      const d = await r.json();
      if (!r.ok) throw new Error(typeof d.detail === "string" ? d.detail : `HTTP ${r.status}`);
      setRows(d.rows ?? []);
      setTotal(Number(d.total) || 0);
      setCounts({
        all: Number(d.counts?.all) || 0,
        entered: Number(d.counts?.entered) || 0,
        unknown: Number(d.counts?.unknown) || 0,
      });
      setDevices(Array.isArray(d.devices) ? d.devices : []);
      setError(null);
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  }, [page, pageSizeOpt, search, decision, zoneId, deviceId, dateFrom, dateTo]);

  useEffect(() => { load(); }, [load]);
  useEffect(() => { setPage(0); }, [search, decision, zoneId, deviceId, dateFrom, dateTo, pageSizeOpt]);

  const totalPages = Math.max(1, Math.ceil(total / resolvePageSize(pageSizeOpt)));
  const from = total === 0 ? 0 : page * resolvePageSize(pageSizeOpt) + 1;
  const to = Math.min(total, (page + 1) * resolvePageSize(pageSizeOpt));

  return (
    <div className="page-shell space-y-4">
      <HrmAttendanceTabs active="punches" />
      <div className="page-header">
        <div>
          <h1 className="page-title">Punch log</h1>
          <p className="page-subtitle">
            Every SpeedFace punch this app collected: who it matched, when, and
            which reader. The Daily sheet tab is the Present / Late / Absent summary.
          </p>
        </div>
        <Button variant="outline" size="sm" className="gap-1.5" onClick={load}>
          <RefreshCw size={13} /> Refresh
        </Button>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <StatusFilterTabs
          value={decision}
          options={DECISIONS.map((o) => ({
            value: o.value,
            label: `${o.label} ${o.value === "all" ? counts.all : counts[o.value]}`,
          }))}
          onChange={setDecision}
        />
        <select
          value={zoneId}
          onChange={(e) => setZoneId(e.target.value)}
          className="h-8 text-xs font-medium border border-border rounded-md bg-card px-2.5"
        >
          <option value="">All zones</option>
          {zones.map((z) => <option key={z.id} value={z.id}>{z.name}</option>)}
        </select>
        <select
          value={deviceId}
          onChange={(e) => setDeviceId(e.target.value)}
          className="h-8 text-xs font-medium border border-border rounded-md bg-card px-2.5"
        >
          <option value="">All readers</option>
          {devices.map((d) => (
            <option key={d.id} value={d.id}>
              {d.zone ? `${d.zone} · ` : ""}{d.serial}
            </option>
          ))}
        </select>
        <Input type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} className="h-8 w-[10.5rem] text-xs" />
        <span className="text-xs text-muted">to</span>
        <Input type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} className="h-8 w-[10.5rem] text-xs" />
      </div>

      <ListToolbar
        placeholder="Search punches by name, PIN, reader, or zone…"
        pageSize={pageSizeOpt}
        pageSizeId="hrm-logs-page-size"
        onPageSizeChange={setPageSizeOpt}
      />

      {error && (
        <div className="bg-destructive/8 border border-destructive/20 text-destructive text-sm px-4 py-3 rounded-md">
          {error}
        </div>
      )}

      <PaginationBar
        page={page}
        totalPages={totalPages}
        onPageChange={setPage}
        summary={total ? `Showing ${from}–${to} of ${total}` : "No punches in this range"}
      />

      {loading ? (
        <PageLoading />
      ) : rows.length === 0 ? (
        <div className="flex flex-col items-center justify-center h-56 text-center bg-card rounded-lg border border-border shadow-card">
          <ScrollText size={22} className="text-muted mb-2" />
          <p className="text-sm font-medium">No punch events</p>
          <p className="text-xs text-muted mt-1">
            Punches appear here after the reader verifies someone and this app collects the log.
          </p>
        </div>
      ) : (
        <div className="bg-card rounded-lg border border-border shadow-card overflow-hidden">
          <div className="table-scroll">
            <table className="w-full text-sm min-w-[860px]">
              <thead>
                <tr className="bg-accent/70 border-b border-border">
                  <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Person</th>
                  <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Result</th>
                  <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">When</th>
                  <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Where</th>
                  <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">How</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => {
                  const entered = r.decision === "entered";
                  const photo = r.photo_url
                    ? `${API_BASE}${r.photo_url}?w=48`
                    : "";
                  return (
                    <tr key={r.id} className="border-b border-border last:border-0">
                      <td className="px-4 py-3">
                        <div className="flex items-center gap-3">
                          <div className="w-9 h-9 rounded-full overflow-hidden border border-border shrink-0 bg-accent">
                            {photo ? (
                              /* eslint-disable-next-line @next/next/no-img-element */
                              <img src={photo} alt="" className="w-full h-full object-cover" />
                            ) : (
                              <div className="w-full h-full flex items-center justify-center text-[10px] font-semibold text-muted">
                                {r.name?.slice(0, 1) || "?"}
                              </div>
                            )}
                          </div>
                          <div>
                            <p className="font-medium text-foreground leading-tight">{r.name}</p>
                            <p className="font-mono text-[10px] text-muted">
                              {r.employee_code || ""}
                            </p>
                          </div>
                        </div>
                      </td>
                      <td className="px-4 py-3">
                        <span className={`text-[11px] font-medium px-1.5 py-0.5 rounded ${
                          entered ? "bg-success/10 text-success" : "bg-destructive/10 text-destructive"
                        }`}>
                          {entered ? "Entered" : "Unknown PIN"}
                        </span>
                      </td>
                      <td className="px-4 py-3 font-mono text-xs whitespace-nowrap">{r.punched_at_local || fmtWhen(r.punched_at)}</td>
                      <td className="px-4 py-3">
                        <p className="text-sm">{r.zone || "Unassigned zone"}</p>
                        <p className="font-mono text-[10px] text-muted">
                          {r.device_serial}{r.lan_ip ? ` · ${r.lan_ip}` : ""}
                        </p>
                      </td>
                      <td className="px-4 py-3 text-xs text-muted">{r.method}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      <PaginationBar
        page={page}
        totalPages={totalPages}
        onPageChange={setPage}
        summary={total ? `Showing ${from}–${to} of ${total}` : "No punches in this range"}
      />
    </div>
  );
}
