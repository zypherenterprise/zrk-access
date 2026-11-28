"use client";

import { PageLoading } from "@/components/ui/zrk-loader";
import { useCallback, useEffect, useState } from "react";
import { ClipboardList, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { API_BASE } from "@/lib/api";
import { LIVE_FETCH } from "@/lib/live-fetch";
import { usePageSearch } from "@/lib/page-search";
import { ListToolbar } from "@/components/filters/ListToolbar";
import { HrmAttendanceTabs } from "@/components/HrmMergedTabs";

interface Zone { id: number; name: string; }
interface AttendanceRow {
  employee_id: number;
  safe_name: string;
  employee_code: string;
  device_pin: string;
  status: string;
  check_in_at: string | null;
  check_out_at: string | null;
}

const STATUS_CLS: Record<string, string> = {
  PRESENT: "bg-success/10 text-success",
  LATE: "bg-warning/10 text-warning",
  ABSENT: "bg-destructive/10 text-destructive",
  INCOMPLETE: "bg-accent text-muted",
};

function fmtTime(iso: string | null): string {
  if (!iso) return "-";
  const d = new Date(iso.endsWith("Z") ? iso : `${iso}Z`);
  if (Number.isNaN(d.getTime())) return "-";
  return d.toLocaleTimeString([], { timeZone: "Asia/Karachi", hour: "2-digit", minute: "2-digit" });
}

function pretty(name: string): string {
  return name.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
}

export default function AttendancePage() {
  const { query: search } = usePageSearch();
  const [zones, setZones] = useState<Zone[]>([]);
  const [zoneId, setZoneId] = useState<string>("");
  const [date, setDate] = useState(() => new Date().toISOString().slice(0, 10));
  const [rows, setRows] = useState<AttendanceRow[]>([]);
  const [counts, setCounts] = useState<Record<string, number>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetch(`${API_BASE}/api/zones`, LIVE_FETCH)
      .then((r) => r.json())
      .then((d) => {
        const zs: Zone[] = d.zones ?? [];
        setZones(zs);
        setZoneId((prev) => prev || (zs[0] ? String(zs[0].id) : ""));
      })
      .catch(() => setZones([]));
  }, []);

  const load = useCallback(async () => {
    if (!zoneId) { setLoading(false); return; }
    setLoading(true);
    try {
      const r = await fetch(`${API_BASE}/api/hrm/attendance?zone_id=${zoneId}&date=${date}`, LIVE_FETCH);
      const d = await r.json();
      if (!r.ok) throw new Error(typeof d.detail === "string" ? d.detail : `HTTP ${r.status}`);
      setRows(d.rows ?? []);
      setCounts(d.counts ?? {});
      setError(null);
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  }, [zoneId, date]);

  useEffect(() => { load(); }, [load]);

  const filtered = rows.filter((r) => {
    const q = search.trim().toLowerCase();
    if (!q) return true;
    return (
      r.safe_name.toLowerCase().includes(q)
      || pretty(r.safe_name).toLowerCase().includes(q)
      || (r.employee_code || "").toLowerCase().includes(q)
    );
  });

  return (
    <div className="page-shell space-y-4">
      <HrmAttendanceTabs active="sheet" />
      <div className="page-header">
        <div>
          <h1 className="page-title">Daily sheet</h1>
          <p className="page-subtitle">
            Who arrived, who was late, and who did not punch. Raw reader events
            are on the Punch log tab.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <select
            value={zoneId}
            onChange={(e) => setZoneId(e.target.value)}
            className="h-8 text-xs font-medium border border-border rounded-md bg-card px-2.5"
          >
            {zones.length === 0 && <option value="">No zones</option>}
            {zones.map((z) => <option key={z.id} value={z.id}>{z.name}</option>)}
          </select>
          <Input type="date" value={date} onChange={(e) => setDate(e.target.value)} className="h-8 w-[10.5rem] text-xs" />
          <Button variant="outline" size="sm" className="gap-1.5" onClick={load}>
            <RefreshCw size={13} /> Refresh
          </Button>
        </div>
      </div>

      <div className="flex flex-wrap gap-2">
        {["PRESENT", "LATE", "ABSENT", "INCOMPLETE"].map((k) => (
          <span key={k} className={`text-[11px] font-medium px-2 py-1 rounded ${STATUS_CLS[k]}`}>
            {k} {counts[k] ?? 0}
          </span>
        ))}
      </div>

      {!loading && <ListToolbar placeholder="Search attendance by name, ID, or PIN…" />}

      {error && (
        <div className="bg-destructive/8 border border-destructive/20 text-destructive text-sm px-4 py-3 rounded-md">
          {error}
        </div>
      )}

      {loading ? (
        <PageLoading />
      ) : filtered.length === 0 ? (
        <div className="flex flex-col items-center justify-center h-56 text-center bg-card rounded-lg border border-border shadow-card">
          <ClipboardList size={22} className="text-muted mb-2" />
          <p className="text-sm font-medium">No attendance rows</p>
          <p className="text-xs text-muted mt-1">Assign employees to this zone, then wait for punches or the IN cutoff.</p>
        </div>
      ) : (
        <div className="bg-card rounded-lg border border-border shadow-card overflow-hidden">
          <div className="table-scroll">
            <table className="w-full text-sm min-w-[720px]">
              <thead>
                <tr className="bg-accent/70 border-b border-border">
                  <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Person</th>
                  <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">ID</th>
                  <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">In</th>
                  <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Out</th>
                  <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Status</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((r) => (
                  <tr key={r.employee_id} className="border-b border-border last:border-0">
                    <td className="px-4 py-3 font-medium">{pretty(r.safe_name)}</td>
                    <td className="px-4 py-3 font-mono text-xs">{r.employee_code}</td>
                    <td className="px-4 py-3 font-mono text-xs">{fmtTime(r.check_in_at)}</td>
                    <td className="px-4 py-3 font-mono text-xs">{fmtTime(r.check_out_at)}</td>
                    <td className="px-4 py-3">
                      <span className={`text-[11px] font-medium px-1.5 py-0.5 rounded ${STATUS_CLS[r.status] || STATUS_CLS.INCOMPLETE}`}>
                        {r.status}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
