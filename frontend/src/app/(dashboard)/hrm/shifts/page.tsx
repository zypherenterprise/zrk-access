"use client";

import { PageLoading, ZrkLoader } from "@/components/ui/zrk-loader";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Clock, Plus, RefreshCw, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { API_BASE } from "@/lib/api";
import { LIVE_FETCH } from "@/lib/live-fetch";
import { usePageSearch } from "@/lib/page-search";
import { ListToolbar } from "@/components/filters/ListToolbar";
import { useAuth } from "@/lib/auth-context";
import { HrmHoursTabs } from "@/components/HrmMergedTabs";

interface Zone { id: number; name: string; }
interface ShiftRow {
  id: number;
  zone_id: number | null;
  zone_name: string | null;
  name: string;
  in_window_start: string;
  in_window_end: string;
  out_window_start: string;
}

function apiError(data: unknown, fallback: string): string {
  if (!data || typeof data !== "object") return fallback;
  const d = data as { detail?: unknown };
  return typeof d.detail === "string" ? d.detail : fallback;
}

function fmtClock(hhmm: string): string {
  const [h, m] = hhmm.split(":").map(Number);
  if (!Number.isFinite(h) || !Number.isFinite(m)) return hhmm;
  const d = new Date();
  d.setHours(h, m, 0, 0);
  return d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

function explainShift(arriveBy: string, lastArrive: string, leaveFrom: string): string {
  return (
    `Check-in: ${fmtClock(arriveBy)}–${fmtClock(lastArrive)} ` +
    `(on time if by ${fmtClock(arriveBy)}, else late). ` +
    `Check-out: from ${fmtClock(leaveFrom)}. ` +
    `Check-out only → Incomplete; none → Absent.`
  );
}

export default function ShiftsPage() {
  const auth = useAuth();
  const canWrite = auth.can("hrm.manage");
  const { query: search } = usePageSearch();
  const [rows, setRows] = useState<ShiftRow[]>([]);
  const [zones, setZones] = useState<Zone[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [zoneId, setZoneId] = useState("");
  const [name, setName] = useState("Morning");
  const [arriveBy, setArriveBy] = useState("06:00");
  const [lastArrive, setLastArrive] = useState("10:00");
  const [leaveFrom, setLeaveFrom] = useState("14:00");
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    try {
      const [sRes, zRes] = await Promise.all([
        fetch(`${API_BASE}/api/hrm/shifts`, LIVE_FETCH),
        fetch(`${API_BASE}/api/zones`, LIVE_FETCH),
      ]);
      const s = await sRes.json();
      if (!sRes.ok) throw new Error(apiError(s, `HTTP ${sRes.status}`));
      setRows(Array.isArray(s) ? s : (s.windows ?? s.shifts ?? []));
      setZones((await zRes.json()).zones ?? []);
      setError(null);
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  async function save() {
    setSaving(true); setError(null);
    try {
      const r = await fetch(`${API_BASE}/api/hrm/shifts`, {
        method: "POST",
        ...LIVE_FETCH,
        headers: { ...LIVE_FETCH.headers, "Content-Type": "application/json" },
        body: JSON.stringify({
          zone_id: zoneId ? Number(zoneId) : null,
          name: name.trim() || "Shift",
          in_window_start: arriveBy,
          in_window_end: lastArrive,
          out_window_start: leaveFrom,
        }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(apiError(d, `HTTP ${r.status}`));
      load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  }

  async function remove(id: number) {
    if (!confirm("Remove this shift? Attendance will use the remaining shifts for that area.")) return;
    const r = await fetch(`${API_BASE}/api/hrm/shifts/${id}`, { method: "DELETE", ...LIVE_FETCH });
    if (!r.ok) {
      const d = await r.json().catch(() => ({}));
      setError(apiError(d, `HTTP ${r.status}`));
      return;
    }
    load();
  }

  const filtered = rows.filter((r) => {
    const q = search.trim().toLowerCase();
    if (!q) return true;
    const label = `${r.name || ""} ${r.zone_name || "whole site"}`;
    return label.toLowerCase().includes(q);
  });

  const grouped = useMemo(() => {
    const map = new Map<string, ShiftRow[]>();
    for (const r of filtered) {
      const key = r.zone_id == null ? "site" : String(r.zone_id);
      const list = map.get(key) ?? [];
      list.push(r);
      map.set(key, list);
    }
    return [...map.entries()].map(([key, shifts]) => ({
      key,
      label: shifts[0].zone_name || "Whole site",
      shifts,
    }));
  }, [filtered]);

  return (
    <div className="page-shell space-y-4">
      <HrmHoursTabs active="shifts" />
      <div className="page-header">
        <div>
          <h1 className="page-title">Attendance shifts</h1>
          <p className="page-subtitle">
            Factories often run 24/7, add Morning, Afternoon, and Night for each
            area. Attendance matches each person&apos;s punches to the best shift.
            Door unlock windows are on the Door unlock tab.
          </p>
        </div>
        <Button variant="outline" size="sm" className="gap-1.5" onClick={load}>
          <RefreshCw size={13} /> Refresh
        </Button>
      </div>

      {!loading && <ListToolbar placeholder="Search shifts by name or area…" />}

      {error && (
        <div className="bg-destructive/8 border border-destructive/20 text-destructive text-sm px-4 py-3 rounded-md">
          {error}
        </div>
      )}

      <div className="rounded-lg border border-border bg-accent/30 px-4 py-3 text-sm text-foreground space-y-1.5">
        <p className="font-medium">How it works</p>
        <ol className="list-decimal pl-5 text-xs text-muted space-y-1 leading-relaxed">
          <li><span className="text-foreground font-medium">Shift name</span>, e.g. Morning, Afternoon, Night.</li>
          <li><span className="text-foreground font-medium">Arrive by / Last arrival</span>, check-in window; on time vs late.</li>
          <li><span className="text-foreground font-medium">Leaving from</span>, punches from this time count as check-out.</li>
        </ol>
        <p className="text-xs text-muted pt-1">
          Add several shifts for the same area. Leave area as “Whole site” for a plant-wide roster.
        </p>
      </div>

      {canWrite && (
        <div className="bg-card rounded-lg border border-border shadow-card p-4 space-y-4">
          <p className="text-sm font-medium">Add a shift</p>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3 items-end">
            <div>
              <label className="block text-xs font-medium text-muted mb-1.5">Which area</label>
              <select value={zoneId} onChange={(e) => setZoneId(e.target.value)}
                className="w-full h-9 rounded-md border border-border bg-card px-2.5 text-sm">
                <option value="">Whole site</option>
                {zones.map((z) => <option key={z.id} value={z.id}>{z.name}</option>)}
              </select>
            </div>
            <div>
              <label className="block text-xs font-medium text-muted mb-1.5">Shift name</label>
              <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="Morning" />
            </div>
            <div>
              <label className="block text-xs font-medium text-muted mb-1.5">Arrive by</label>
              <Input type="time" value={arriveBy} onChange={(e) => setArriveBy(e.target.value)} />
            </div>
            <div>
              <label className="block text-xs font-medium text-muted mb-1.5">Last arrival</label>
              <Input type="time" value={lastArrive} onChange={(e) => setLastArrive(e.target.value)} />
            </div>
            <div>
              <label className="block text-xs font-medium text-muted mb-1.5">Leaving from</label>
              <Input type="time" value={leaveFrom} onChange={(e) => setLeaveFrom(e.target.value)} />
            </div>
          </div>
          <p className="text-xs text-muted leading-relaxed">
            {explainShift(arriveBy, lastArrive, leaveFrom)}
          </p>
          <Button onClick={save} disabled={saving} className="gap-1.5">
            {saving ? <ZrkLoader size={14} /> : <Plus size={14} />}
            Add shift
          </Button>
        </div>
      )}

      {loading ? (
        <PageLoading className="h-32" />
      ) : grouped.length === 0 ? (
        <div className="flex flex-col items-center justify-center h-44 text-center bg-card rounded-lg border border-border shadow-card">
          <Clock size={22} className="text-muted mb-2" />
          <p className="text-sm font-medium">No shifts saved yet</p>
          <p className="text-xs text-muted mt-1 max-w-xs">
            Add Morning / Afternoon / Night so attendance knows who is on time.
          </p>
        </div>
      ) : (
        <div className="space-y-4">
          {grouped.map((g) => (
            <div key={g.key} className="space-y-2">
              <p className="text-xs font-semibold text-muted uppercase tracking-wide px-0.5">
                {g.label}
                <span className="font-normal normal-case tracking-normal text-muted">
                  {" "}· {g.shifts.length} shift{g.shifts.length === 1 ? "" : "s"}
                </span>
              </p>
              {g.shifts.map((r) => (
                <div key={r.id} className="bg-card rounded-lg border border-border shadow-card px-4 py-3 flex items-start justify-between gap-3">
                  <div className="min-w-0">
                    <p className="text-sm font-medium">{r.name || "Shift"}</p>
                    <p className="text-xs text-muted mt-1 leading-relaxed">
                      {explainShift(r.in_window_start, r.in_window_end, r.out_window_start)}
                    </p>
                  </div>
                  {canWrite && (
                    <Button size="sm" variant="ghost" className="h-7 w-7 p-0 shrink-0 text-muted hover:text-destructive" onClick={() => remove(r.id)}>
                      <Trash2 size={13} />
                    </Button>
                  )}
                </div>
              ))}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
