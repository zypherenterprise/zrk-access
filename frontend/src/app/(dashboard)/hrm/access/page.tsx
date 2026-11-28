"use client";

import { PageLoading, ZrkLoader } from "@/components/ui/zrk-loader";
import { useCallback, useEffect, useState } from "react";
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
type DayKey = "sun" | "mon" | "tue" | "wed" | "thu" | "fri" | "sat";
const DAYS: { key: DayKey; label: string }[] = [
  { key: "mon", label: "Mon" },
  { key: "tue", label: "Tue" },
  { key: "wed", label: "Wed" },
  { key: "thu", label: "Thu" },
  { key: "fri", label: "Fri" },
  { key: "sat", label: "Sat" },
  { key: "sun", label: "Sun" },
];

interface ScheduleRow {
  id: number;
  zone_id: number | null;
  zone_name?: string | null;
  name: string;
  always_open: boolean;
  days: Record<string, [string, string]>;
  zk_tz_id: number;
  summary: string;
}

function apiError(data: unknown, fallback: string): string {
  if (!data || typeof data !== "object") return fallback;
  const d = data as { detail?: unknown };
  return typeof d.detail === "string" ? d.detail : fallback;
}

function blankDays(): Record<DayKey, [string, string]> {
  const o = {} as Record<DayKey, [string, string]>;
  for (const { key } of DAYS) o[key] = ["09:00", "18:00"];
  return o;
}

export default function AccessHoursPage() {
  const auth = useAuth();
  const canWrite = auth.can("hrm.manage");
  const { query: search } = usePageSearch();
  const [rows, setRows] = useState<ScheduleRow[]>([]);
  const [zones, setZones] = useState<Zone[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [flash, setFlash] = useState<string | null>(null);
  const [zoneId, setZoneId] = useState("");
  const [name, setName] = useState("Access hours");
  const [alwaysOpen, setAlwaysOpen] = useState(true);
  const [days, setDays] = useState(blankDays);
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    try {
      const [sRes, zRes] = await Promise.all([
        fetch(`${API_BASE}/api/hrm/access-schedules`, LIVE_FETCH),
        fetch(`${API_BASE}/api/zones`, LIVE_FETCH),
      ]);
      const s = await sRes.json();
      if (!sRes.ok) throw new Error(apiError(s, `HTTP ${sRes.status}`));
      setRows(Array.isArray(s) ? s : (s.schedules ?? []));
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
    setSaving(true); setError(null); setFlash(null);
    try {
      const r = await fetch(`${API_BASE}/api/hrm/access-schedules`, {
        method: "POST",
        ...LIVE_FETCH,
        headers: { ...LIVE_FETCH.headers, "Content-Type": "application/json" },
        body: JSON.stringify({
          zone_id: zoneId ? Number(zoneId) : null,
          name,
          always_open: alwaysOpen,
          days: alwaysOpen ? null : days,
          zk_tz_id: 1,
          push: true,
        }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(apiError(d, `HTTP ${r.status}`));
      setFlash(d.push?.message || "Saved and queued on readers.");
      load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  }

  async function remove(id: number) {
    if (!confirm("Remove these device hours for that area? Whole-site hours will apply instead.")) return;
    const r = await fetch(`${API_BASE}/api/hrm/access-schedules/${id}`, {
      method: "DELETE",
      ...LIVE_FETCH,
    });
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
    const label = r.zone_name || r.name || "whole site";
    return label.toLowerCase().includes(q) || (r.summary || "").toLowerCase().includes(q);
  });

  return (
    <div className="page-shell space-y-4">
      <HrmHoursTabs active="access" />
      <div className="page-header">
        <div>
          <h1 className="page-title">Door unlock</h1>
          <p className="page-subtitle">
            Time Periods written to SpeedFace readers, when a verified person
            may unlock the door. Attendance Present / Late / Absent uses the
            Attendance shifts tab.
          </p>
        </div>
        <Button variant="outline" size="sm" className="gap-1.5" onClick={load}>
          <RefreshCw size={13} /> Refresh
        </Button>
      </div>

      {!loading && <ListToolbar placeholder="Search by area…" />}

      {error && (
        <div className="bg-destructive/8 border border-destructive/20 text-destructive text-sm px-4 py-3 rounded-md">
          {error}
        </div>
      )}
      {flash && (
        <div className="bg-primary/8 border border-primary/20 text-foreground text-sm px-4 py-3 rounded-md">
          {flash}
        </div>
      )}

      <div className="rounded-lg border border-border bg-accent/30 px-4 py-3 text-sm text-foreground space-y-1.5">
        <p className="font-medium">How it works</p>
        <ol className="list-decimal pl-5 text-xs text-muted space-y-1 leading-relaxed">
          <li>Save hours here, the app queues them to every matching SpeedFace.</li>
          <li>The reader must use this app as Cloud Server (ADMS) so commands apply.</li>
          <li>If the device said Failed with no Time Period defined, save <span className="text-foreground font-medium">Always open</span> for Whole site.</li>
        </ol>
      </div>

      {canWrite && (
        <div className="bg-card rounded-lg border border-border shadow-card p-4 space-y-4">
          <p className="text-sm font-medium">Add or update hours</p>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3 items-end">
            <div>
              <label className="block text-xs font-medium text-muted mb-1.5">Which area</label>
              <select
                value={zoneId}
                onChange={(e) => setZoneId(e.target.value)}
                className="w-full h-9 rounded-md border border-border bg-card px-2.5 text-sm"
              >
                <option value="">Whole site</option>
                {zones.map((z) => (
                  <option key={z.id} value={z.id}>{z.name}</option>
                ))}
              </select>
            </div>
            <div>
              <label className="block text-xs font-medium text-muted mb-1.5">Label</label>
              <Input value={name} onChange={(e) => setName(e.target.value)} />
            </div>
            <div className="flex items-center gap-2 h-9">
              <input
                id="always-open"
                type="checkbox"
                checked={alwaysOpen}
                onChange={(e) => setAlwaysOpen(e.target.checked)}
                className="h-4 w-4 rounded border-border"
              />
              <label htmlFor="always-open" className="text-sm">
                Always open (00:00–23:59 every day)
              </label>
            </div>
          </div>

          {!alwaysOpen && (
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
              {DAYS.map(({ key, label }) => (
                <div key={key} className="space-y-1.5">
                  <p className="text-xs font-medium text-muted">{label}</p>
                  <div className="flex items-center gap-1.5">
                    <Input
                      type="time"
                      value={days[key][0]}
                      onChange={(e) =>
                        setDays((prev) => ({ ...prev, [key]: [e.target.value, prev[key][1]] }))
                      }
                    />
                    <span className="text-xs text-muted">–</span>
                    <Input
                      type="time"
                      value={days[key][1]}
                      onChange={(e) =>
                        setDays((prev) => ({ ...prev, [key]: [prev[key][0], e.target.value] }))
                      }
                    />
                  </div>
                </div>
              ))}
            </div>
          )}

          <Button onClick={save} disabled={saving} className="gap-1.5">
            {saving ? <ZrkLoader size={14} /> : <Plus size={14} />}
            Save and push to readers
          </Button>
        </div>
      )}

      {loading ? (
        <PageLoading className="h-32" />
      ) : filtered.length === 0 ? (
        <div className="flex flex-col items-center justify-center h-44 text-center bg-card rounded-lg border border-border shadow-card">
          <Clock size={22} className="text-muted mb-2" />
          <p className="text-sm font-medium">No device hours yet</p>
          <p className="text-xs text-muted mt-1 max-w-sm">
            Save whole-site Always open above so readers stop failing unlocks with empty Time Periods.
          </p>
        </div>
      ) : (
        <div className="space-y-2">
          {filtered.map((r) => (
            <div
              key={r.id}
              className="bg-card rounded-lg border border-border shadow-card px-4 py-3 flex items-start justify-between gap-3"
            >
              <div className="min-w-0">
                <p className="text-sm font-medium">
                  {r.zone_name || "Whole site"}
                  {r.name ? <span className="text-muted font-normal"> · {r.name}</span> : null}
                </p>
                <p className="text-xs text-muted mt-1 leading-relaxed">{r.summary}</p>
              </div>
              {canWrite && r.zone_id != null && (
                <Button
                  size="sm"
                  variant="ghost"
                  className="h-7 w-7 p-0 shrink-0 text-muted hover:text-destructive"
                  onClick={() => remove(r.id)}
                >
                  <Trash2 size={13} />
                </Button>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
