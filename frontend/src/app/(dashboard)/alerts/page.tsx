"use client";

import { useState, useEffect, useCallback } from "react";
import { AlertTriangle, ShieldX, DoorOpen, ShieldCheck, X, RefreshCw } from "lucide-react";
import { PageLoading } from "@/components/ui/zrk-loader";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { API_BASE } from "@/lib/api";
import { usePageSearch } from "@/lib/page-search";
import { ListToolbar } from "@/components/filters/ListToolbar";

/* ── Types ─────────────────────────────────────────────────────────────── */

type Severity = "high" | "medium" | "low";
type AlertType = "unauthorized" | "camera_offline" | "open_door" | string;

interface AlertRow {
  id:          number;
  type:        AlertType;
  severity:    Severity;
  description: string;
  gate:        string;
  timestamp:   string;
  dismissed:   number;
}

/* ── Config maps ────────────────────────────────────────────────────────── */

const SEV_CONFIG: Record<Severity, {
  variant: "destructive" | "warning" | "muted";
  label:   string;
  bg:      string;
  iconClr: string;
}> = {
  high:   { variant: "destructive", label: "High",   bg: "bg-destructive/10", iconClr: "text-destructive" },
  medium: { variant: "warning",     label: "Medium", bg: "bg-warning/10",     iconClr: "text-warning" },
  low:    { variant: "muted",       label: "Low",    bg: "bg-accent",       iconClr: "text-muted" },
};

const TYPE_ICONS: Record<string, React.ElementType> = {
  unauthorized:          ShieldX,
  unauthorized_bypass:   ShieldX,
  zk_unknown_pin:        ShieldX,
  camera_offline:        AlertTriangle,
  open_door:             DoorOpen,
};

function fmtTs(ts: string) {
  const d = new Date(ts + "Z");
  return d.toLocaleString("en-US", {
    month: "short", day: "numeric",
    hour: "2-digit", minute: "2-digit",
  });
}

/* ── Page ──────────────────────────────────────────────────────────────── */

export default function AlertsPage() {
  const { query: search } = usePageSearch();
  const [alerts,  setAlerts]  = useState<AlertRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [error,   setError]   = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res  = await fetch(`${API_BASE}/api/alerts?limit=200`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      setAlerts(data.alerts ?? []);
    } catch (err) {
      setError(String(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
    const id = setInterval(load, 15_000); // auto-refresh every 15s
    return () => clearInterval(id);
  }, [load]);

  const filtered = alerts.filter((a) => {
    if (!search) return true;
    const q = search.toLowerCase();
    return (
      a.description.toLowerCase().includes(q)
      || a.type.toLowerCase().includes(q)
      || (a.gate ?? "").toLowerCase().includes(q)
      || a.severity.toLowerCase().includes(q)
    );
  });

  async function dismiss(id: number) {
    try {
      await fetch(`${API_BASE}/api/alerts/${id}/dismiss`, { method: "POST" });
      setAlerts((prev) => prev.filter((a) => a.id !== id));
    } catch {}
  }

  async function dismissAll() {
    await Promise.all(alerts.map((a) => fetch(`${API_BASE}/api/alerts/${a.id}/dismiss`, { method: "POST" })));
    setAlerts([]);
  }

  return (
    <div className="page-shell">
      {/* Header */}
      <div className="page-header">
        <div>
          <h1 className="page-title">Alerts</h1>
          <p className="page-subtitle">
            {loading ? "Loading…" : `${alerts.length} active alert${alerts.length !== 1 ? "s" : ""}`}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" onClick={load} className="gap-1.5">
            <RefreshCw size={13} strokeWidth={1.5} />
            Refresh
          </Button>
          {alerts.length > 0 && (
            <Button variant="outline" size="sm" onClick={dismissAll}>
              Dismiss All
            </Button>
          )}
        </div>
      </div>

      {/* Error */}
      {error && (
        <div className="bg-destructive/8 border border-destructive/20 text-destructive text-sm px-4 py-3 rounded-md">
          Failed to load alerts ({error})
        </div>
      )}

      {/* Empty state */}
      {!loading && !error && filtered.length === 0 && alerts.length === 0 && (
        <div className="flex flex-col items-center justify-center h-64 text-center">
          <div className="w-14 h-14 rounded-full bg-success/10 flex items-center justify-center mb-4">
            <ShieldCheck size={28} strokeWidth={1.5} className="text-success" />
          </div>
          <p className="text-sm font-semibold text-foreground">No active alerts</p>
          <p className="text-xs text-muted mt-1">
            All security events have been reviewed. The system is monitoring.
          </p>
        </div>
      )}

      {!loading && alerts.length > 0 && (
        <ListToolbar placeholder="Search alerts by description, type, gate…" />
      )}

      {/* Loading skeletons */}
      {loading && <PageLoading />}

      {/* Alert list */}
      {!loading && alerts.length > 0 && filtered.length === 0 && (
        <div className="bg-card rounded-lg border border-border shadow-card p-8 text-center">
          <p className="text-sm text-muted">No alerts match &ldquo;{search}&rdquo;.</p>
        </div>
      )}

      {!loading && filtered.length > 0 && (
        <div className="space-y-3">
          {filtered.map((alert) => {
            const sev  = SEV_CONFIG[alert.severity] ?? SEV_CONFIG.medium;
            const Icon = TYPE_ICONS[alert.type] ?? AlertTriangle;
            return (
              <div
                key={alert.id}
                className="flex flex-col sm:flex-row items-start gap-3 sm:gap-4 bg-card rounded-lg border border-border shadow-card p-3 sm:p-4"
              >
                <div className={`w-9 h-9 rounded-md flex items-center justify-center shrink-0 ${sev.bg}`}>
                  <Icon size={17} strokeWidth={1.5} className={sev.iconClr} />
                </div>

                <div className="flex-1 min-w-0">
                  <div className="flex items-center gap-2 mb-1 flex-wrap">
                    <Badge variant={sev.variant}>{sev.label}</Badge>
                    {alert.gate && (
                      <span className="text-xs text-muted">{alert.gate}</span>
                    )}
                    <span className="text-xs text-muted">· {fmtTs(alert.timestamp)}</span>
                  </div>
                  <p className="text-sm text-foreground">{alert.description}</p>
                </div>

                <button
                  onClick={() => dismiss(alert.id)}
                  className="shrink-0 p-2 rounded-md text-muted hover:text-foreground hover:bg-accent transition-colors touch-target flex items-center justify-center"
                  aria-label="Dismiss"
                >
                  <X size={14} strokeWidth={1.5} />
                </button>
              </div>
            );
          })}
        </div>
      )}

      {/* Info panel */}
      <div className="bg-primary-light/50 border border-primary/10 rounded-lg px-4 py-3 mt-2">
        <p className="text-xs text-primary font-medium mb-1">System-generated alerts</p>
        <p className="text-xs text-muted">
          Alerts are written automatically when: an unauthorized face is detected (high severity),
          a camera goes offline, or a door is held open. Each alert fires at most once per 60 seconds
          per location to prevent spam.
        </p>
      </div>
    </div>
  );
}
