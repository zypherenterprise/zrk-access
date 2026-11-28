"use client";

import { PageLoading, ZrkLoader } from "@/components/ui/zrk-loader";
import { useState, useEffect, useCallback } from "react";
import { MapPin, Plus, Pencil, Trash2, RefreshCw, CheckCircle, XCircle, Shield, Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import { API_BASE as API } from "@/lib/api";

/** Lifted verbatim from the former /zones page. The only behavioural change is
 *  the search box: it is local state now rather than usePageSearch, because the
 *  shared one rewrites the URL and would strip the #section hash. */

interface Zone {
  id:          number;
  name:        string;
  description: string;
  created_at:  string;
}

/* ── Zone form dialog ──────────────────────────────────────────────────── */

interface ZoneDialogProps {
  open:     boolean;
  zone?:    Zone | null;
  onClose:  () => void;
  onSaved:  () => void;
}

function ZoneDialog({ open, zone, onClose, onSaved }: ZoneDialogProps) {
  const [name,    setName]    = useState("");
  const [desc,    setDesc]    = useState("");
  const [loading, setLoading] = useState(false);
  const [status,  setStatus]  = useState<{ type: "success" | "error" | null; msg: string }>({ type: null, msg: "" });

  useEffect(() => {
    setName(zone?.name        ?? "");
    setDesc(zone?.description ?? "");
    setStatus({ type: null, msg: "" });
  }, [zone, open]);

  const save = async () => {
    if (!name.trim()) { setStatus({ type: "error", msg: "Zone name is required." }); return; }
    setLoading(true);
    try {
      const url    = zone ? `${API}/api/zones/${zone.id}` : `${API}/api/zones`;
      const method = zone ? "PATCH" : "POST";
      const r      = await fetch(url, {
        method,
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body:    JSON.stringify({ name: name.trim(), description: desc.trim() }),
      });
      if (!r.ok) {
        const err = await r.json().catch(() => ({ detail: "Request failed." }));
        throw new Error(err.detail ?? "Request failed.");
      }
      setStatus({ type: "success", msg: zone ? "Zone updated." : "Zone created." });
      setTimeout(() => { onSaved(); onClose(); }, 800);
    } catch (e: unknown) {
      setStatus({ type: "error", msg: e instanceof Error ? e.message : "Failed to save zone." });
    } finally {
      setLoading(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(v) => !v && onClose()}>
      <DialogContent className="max-w-sm">
        <DialogHeader>
          <DialogTitle>{zone ? "Edit Zone" : "New Zone"}</DialogTitle>
          <DialogDescription>
            {zone ? "Update the zone details." : "Define a new access zone for this facility."}
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-4">
          <div>
            <label className="block text-xs font-medium text-muted mb-1.5">Zone Name *</label>
            <Input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g. Production Floor A"
              onKeyDown={(e) => e.key === "Enter" && save()}
            />
          </div>
          <div>
            <label className="block text-xs font-medium text-muted mb-1.5">Description</label>
            <Input
              value={desc}
              onChange={(e) => setDesc(e.target.value)}
              placeholder="Optional brief description"
            />
          </div>

          {status.type && (
            <div className={`flex items-center gap-2 px-3 py-2.5 rounded-md text-sm ${
              status.type === "success"
                ? "bg-success/10 border border-success/20 text-success"
                : "bg-destructive/10 border border-destructive/20 text-destructive"
            }`}>
              {status.type === "success" ? <CheckCircle size={14} /> : <XCircle size={14} />}
              {status.msg}
            </div>
          )}

          <div className="flex gap-2 pt-1">
            <Button variant="outline" className="flex-1" onClick={onClose}>Cancel</Button>
            <Button className="flex-1" onClick={save} disabled={loading}>
              {loading ? (
                <span className="flex items-center gap-2">
                  <ZrkLoader size={16} onPrimary />
                  Saving…
                </span>
              ) : (
                zone ? "Save Changes" : "Create Zone"
              )}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}

/* ── Section ───────────────────────────────────────────────────────────── */

export function ZonesSection() {
  const [search,      setSearch]      = useState("");
  const [zones,       setZones]       = useState<Zone[]>([]);
  const [loading,     setLoading]     = useState(true);
  const [dialogOpen,  setDialogOpen]  = useState(false);
  const [editZone,    setEditZone]    = useState<Zone | null>(null);
  const [deleting,    setDeleting]    = useState<number | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const r = await fetch(`${API}/api/zones`, { credentials: "include" });
      const d = await r.json();
      setZones(d.zones ?? []);
    } catch {}
    finally { setLoading(false); }
  }, []);

  useEffect(() => { load(); }, [load]);

  const filtered = zones.filter((z) => {
    if (!search) return true;
    const q = search.toLowerCase();
    return z.name.toLowerCase().includes(q) || (z.description ?? "").toLowerCase().includes(q);
  });

  const deleteZone = async (zone: Zone) => {
    if (!confirm(`Delete zone "${zone.name}"? All employee assignments for this zone will also be removed.`)) return;
    setDeleting(zone.id);
    try {
      await fetch(`${API}/api/zones/${zone.id}`, { method: "DELETE", credentials: "include" });
      await load();
    } catch {}
    finally { setDeleting(null); }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-foreground">Access Zones</h2>
          <p className="text-sm text-muted mt-0.5">
            {zones.length} zone{zones.length !== 1 ? "s" : ""} defined · assign these to employees and cameras
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" onClick={load} className="gap-1.5">
            <RefreshCw size={13} strokeWidth={1.5} />
            Refresh
          </Button>
          <Button size="sm" onClick={() => { setEditZone(null); setDialogOpen(true); }} className="gap-1.5">
            <Plus size={14} strokeWidth={1.5} />
            Add Zone
          </Button>
        </div>
      </div>

      {!loading && zones.length > 0 && (
        <div className="relative max-w-sm">
          <Search
            size={14}
            strokeWidth={1.5}
            className="absolute left-3 top-1/2 -translate-y-1/2 text-muted pointer-events-none"
          />
          <Input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search zones by name or description…"
            className="pl-8 h-8 text-sm"
          />
        </div>
      )}

      <div className="flex items-start gap-3 p-4 bg-primary/5 border border-primary/15 rounded-lg">
        <Shield size={16} strokeWidth={1.5} className="text-primary mt-0.5 shrink-0" />
        <div className="text-sm text-foreground space-y-0.5">
          <p className="font-medium">How zones work</p>
          <p className="text-muted text-xs leading-relaxed">
            Each camera is assigned to a zone (set in <strong>Cameras → Edit</strong>).
            During enrolment, specify which zones an employee can access.
            A face recognition event is <span className="text-success font-medium">Authorized</span> only when
            the employee is cleared for that camera&apos;s zone; otherwise it logs
            a <span className="text-warning font-medium">Zone Violation</span>.
            Unrecognised faces are logged as <span className="text-destructive font-medium">Unknown Person</span>.
          </p>
        </div>
      </div>

      {loading ? (
        <PageLoading />
      ) : zones.length === 0 ? (
        <div className="flex flex-col items-center justify-center h-56 text-center bg-card rounded-lg border border-border shadow-card">
          <div className="w-12 h-12 rounded-full bg-accent flex items-center justify-center mb-3">
            <MapPin size={22} strokeWidth={1.5} className="text-muted" />
          </div>
          <p className="text-sm font-medium text-foreground">No zones defined yet</p>
          <p className="text-xs text-muted mt-1 mb-4">
            Create zones like &ldquo;Main Entrance&rdquo; or &ldquo;Production Floor&rdquo; to enable location-based access control.
          </p>
          <Button size="sm" onClick={() => { setEditZone(null); setDialogOpen(true); }} className="gap-1.5">
            <Plus size={14} strokeWidth={1.5} />
            Add First Zone
          </Button>
        </div>
      ) : filtered.length === 0 ? (
        <div className="bg-card rounded-lg border border-border shadow-card p-8 text-center">
          <p className="text-sm text-muted">No zones match &ldquo;{search}&rdquo;.</p>
        </div>
      ) : (
        <div className="bg-card rounded-lg border border-border shadow-card overflow-hidden">
          <div className="table-scroll">
          <table className="w-full text-sm min-w-[480px]">
            <thead>
              <tr className="bg-accent/70 border-b border-border">
                <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Zone</th>
                <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Description</th>
                <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Created</th>
                <th className="h-10 px-4 text-right text-xs font-semibold text-muted uppercase tracking-wide">Actions</th>
              </tr>
            </thead>
            <tbody>
              {filtered.map((zone) => (
                <tr key={zone.id} className="border-b border-border last:border-0 hover:bg-accent transition-colors">
                  <td className="px-4 py-3">
                    <div className="flex items-center gap-2.5">
                      <div className="w-7 h-7 rounded bg-primary/10 flex items-center justify-center shrink-0">
                        <MapPin size={13} strokeWidth={1.5} className="text-primary" />
                      </div>
                      <span className="font-medium text-foreground">{zone.name}</span>
                    </div>
                  </td>
                  <td className="px-4 py-3 text-muted text-sm">
                    {zone.description || <span className="italic text-muted">, </span>}
                  </td>
                  <td className="px-4 py-3">
                    <span className="text-xs font-mono text-muted">
                      {zone.created_at ? zone.created_at.slice(0, 10) : "-"}
                    </span>
                  </td>
                  <td className="px-4 py-3">
                    <div className="flex items-center gap-1 justify-end">
                      <Button
                        size="sm" variant="ghost"
                        className="h-7 w-7 p-0 text-muted hover:text-primary hover:bg-primary/10"
                        onClick={() => { setEditZone(zone); setDialogOpen(true); }}
                        title="Edit zone"
                      >
                        <Pencil size={13} />
                      </Button>
                      <Button
                        size="sm" variant="ghost"
                        className="h-7 w-7 p-0 text-muted hover:text-destructive hover:bg-destructive/10"
                        onClick={() => deleteZone(zone)}
                        disabled={deleting === zone.id}
                        title="Delete zone"
                      >
                        {deleting === zone.id ? (
                          <ZrkLoader size={14} />
                        ) : (
                          <Trash2 size={13} />
                        )}
                      </Button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          </div>
        </div>
      )}

      <ZoneDialog
        open={dialogOpen}
        zone={editZone}
        onClose={() => setDialogOpen(false)}
        onSaved={load}
      />
    </div>
  );
}
