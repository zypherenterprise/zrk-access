"use client";

import { PageLoading, ZrkLoader } from "@/components/ui/zrk-loader";
/**
 * Relay hardware, one card per physical HW-584 (16-channel, ENC28J60
 * Ethernet) relay board, each with its own LAN IP. A factory with many gates
 * wires each gate's door to its own board here, then assigns it to a camera
 * from Cameras ▸ Edit ("Relay / gate hardware"). No assignment = the legacy
 * single site-wide door (Settings ▸ Hardware), unchanged. ZKTeco readers
 * do not use these boards, they fire the lock wired to the reader.
 */

import { useState, useEffect, useCallback } from "react";
import {
  Cpu, Plus, RefreshCw, Pencil, Trash2, CheckCircle, XCircle, Wifi, Timer, Radio, ShieldAlert,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import { API_BASE } from "@/lib/api";
import { usePageSearch } from "@/lib/page-search";
import { useAuth } from "@/lib/auth-context";

interface Relay {
  id: number;
  name: string;
  backend: "hw584";
  host: string;
  port: number;
  path_port: string;
  channel: number;
  hold_secs: number;
  timeout_secs: number;
  enabled: boolean;
  notes: string;
  last_test_at: string;
  last_test_ok: boolean | null;
  last_test_msg: string;
  unlocked: boolean;
}

function timeAgo(iso: string): string {
  if (!iso) return "never";
  const ms = Date.now() - new Date(iso + "Z").getTime();
  if (!Number.isFinite(ms) || ms < 0) return "never";
  const s = Math.floor(ms / 1000);
  if (s < 60) return `${s}s ago`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ago`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}h ago`;
  return `${Math.floor(h / 24)}d ago`;
}

interface FormProps {
  open: boolean;
  onClose: () => void;
  onSaved: () => void;
  initial?: Relay | null;
}

const RELAY_BACKEND: "hw584" = "hw584";

function RelayFormDialog({ open, onClose, onSaved, initial }: FormProps) {
  const editing = !!initial;
  const [name, setName] = useState("");
  const [host, setHost] = useState("");
  const [port, setPort] = useState("80");
  const [pathPort, setPathPort] = useState("30000");
  const [channel, setChannel] = useState("1");
  const [holdSecs, setHoldSecs] = useState("5");
  const [timeoutSecs, setTimeoutSecs] = useState("1.5");
  const [notes, setNotes] = useState("");
  const [enabled, setEnabled] = useState(true);
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [testState, setTestState] = useState<"idle" | "testing" | "ok" | "fail">("idle");
  const [testMsg, setTestMsg] = useState<string | null>(null);

  useEffect(() => {
    if (open) {
      setName(initial?.name ?? "");
      setHost(initial?.host ?? "");
      setPort(String(initial?.port ?? 80));
      setPathPort(initial?.path_port ?? "30000");
      setChannel(String(initial?.channel ?? 1));
      setHoldSecs(String(initial?.hold_secs ?? 5));
      setTimeoutSecs(String(initial?.timeout_secs ?? 1.5));
      setNotes(initial?.notes ?? "");
      setEnabled(initial?.enabled ?? true);
      setErr(null);
      setTestState("idle");
      setTestMsg(null);
    }
  }, [open, initial]);

  async function testConnectivity() {
    setTestState("testing");
    setTestMsg(null);
    try {
      const r = await fetch(`${API_BASE}/api/relays/probe`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          backend: RELAY_BACKEND, host: host.trim(), port: Number(port) || 80,
          path_port: pathPort, channel: Number(channel) || 1,
          timeout_secs: Number(timeoutSecs) || 1.5,
        }),
      });
      const d = await r.json().catch(() => ({}));
      setTestState(d.success ? "ok" : "fail");
      setTestMsg(d.message || (d.success ? "Reachable" : "Not reachable"));
    } catch (e) {
      setTestState("fail");
      setTestMsg(String(e));
    }
  }

  async function save() {
    if (!name.trim()) { setErr("Name is required."); return; }
    if (!host.trim()) { setErr("Host / IP address is required."); return; }
    setSaving(true);
    setErr(null);
    try {
      const method = editing ? "PATCH" : "POST";
      const url = editing ? `${API_BASE}/api/relays/${initial!.id}` : `${API_BASE}/api/relays`;
      const body = {
        name: name.trim(), backend: RELAY_BACKEND, host: host.trim(),
        port: Number(port) || 80, path_port: pathPort, channel: Number(channel) || 1,
        hold_secs: Number(holdSecs) || 5, timeout_secs: Number(timeoutSecs) || 1.5,
        enabled, notes,
      };
      const r = await fetch(url, {
        method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      });
      if (!r.ok) {
        const d = await r.json().catch(() => ({}));
        throw new Error(d.detail || `HTTP ${r.status}`);
      }
      onSaved();
      onClose();
    } catch (e) {
      setErr(String(e));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(v) => !v && onClose()}>
      <DialogContent className="max-w-md max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{editing ? "Edit Relay" : "Add Relay Hardware"}</DialogTitle>
          <DialogDescription>
            Test connectivity before saving, just like adding a camera.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3">
          <div>
            <label className="block text-xs font-medium text-muted mb-1.5">Name *</label>
            <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="Main Gate Relay" />
          </div>

          <div className="flex items-center gap-1.5 px-1 text-xs text-muted">
            <Radio size={13} strokeWidth={2} className="text-primary" />
            Board type: <span className="font-medium text-foreground">HW-584 (16-channel)</span>
          </div>

          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="block text-xs font-medium text-muted mb-1.5">Host / IP *</label>
              <Input value={host} onChange={(e) => setHost(e.target.value)} placeholder="192.168.1.50" className="font-mono text-xs" />
            </div>
            <div>
              <label className="block text-xs font-medium text-muted mb-1.5">Port</label>
              <Input value={port} onChange={(e) => setPort(e.target.value)} placeholder="80" className="font-mono text-xs" />
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="block text-xs font-medium text-muted mb-1.5">Path port</label>
              <Input value={pathPort} onChange={(e) => setPathPort(e.target.value)} placeholder="30000" className="font-mono text-xs" />
            </div>
            <div>
              <label className="block text-xs font-medium text-muted mb-1.5">Channel (1-16)</label>
              <Input value={channel} onChange={(e) => setChannel(e.target.value)} placeholder="1" className="font-mono text-xs" />
            </div>
          </div>

          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="block text-xs font-medium text-muted mb-1.5">
                Hold open (seconds) <span className="font-normal">,  auto-relock after this</span>
              </label>
              <Input value={holdSecs} onChange={(e) => setHoldSecs(e.target.value)} placeholder="5" className="font-mono text-xs" />
            </div>
            <div>
              <label className="block text-xs font-medium text-muted mb-1.5">Timeout (seconds)</label>
              <Input value={timeoutSecs} onChange={(e) => setTimeoutSecs(e.target.value)} placeholder="1.5" className="font-mono text-xs" />
            </div>
          </div>

          <div>
            <label className="block text-xs font-medium text-muted mb-1.5">Notes</label>
            <Input value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="Gate 3, near loading dock" />
          </div>

          <label className="flex items-center gap-2 px-1 text-xs text-foreground cursor-pointer">
            <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} className="accent-primary w-3.5 h-3.5" />
            Enabled
          </label>

          <Button type="button" variant="outline" className="w-full gap-1.5" onClick={testConnectivity} disabled={testState === "testing" || !host.trim()}>
            {testState === "testing" ? <ZrkLoader size={14} /> : <Wifi size={14} strokeWidth={1.5} />}
            Test connectivity
          </Button>
          {testMsg && (
            <p className={`text-xs flex items-start gap-1.5 ${testState === "ok" ? "text-success" : "text-destructive"}`}>
              {testState === "ok" ? <CheckCircle size={13} className="mt-px shrink-0" /> : <XCircle size={13} className="mt-px shrink-0" />}
              {testMsg}
            </p>
          )}

          {err && <p className="text-xs text-destructive">{err}</p>}

          <div className="flex gap-2 pt-1">
            <Button variant="outline" className="flex-1" onClick={onClose} disabled={saving}>Cancel</Button>
            <Button className="flex-1" onClick={save} disabled={saving}>
              {saving ? <ZrkLoader size={14} /> : <CheckCircle size={14} />}
              {editing ? "Save Changes" : "Add Relay"}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}

/* ── Card ──────────────────────────────────────────────────────────────── */

function RelayCard({
  relay, onEdit, onDelete, onTest, testing, canWrite,
}: {
  relay: Relay; onEdit: (r: Relay) => void; onDelete: (id: number) => void;
  onTest: (id: number) => void; testing: boolean; canWrite: boolean;
}) {
  return (
    <div className="bg-card rounded-lg border border-border shadow-card p-4 space-y-3">
      <div className="flex items-start justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          <div className="w-9 h-9 rounded-md bg-accent flex items-center justify-center shrink-0">
            <Cpu size={17} strokeWidth={1.5} className="text-muted" />
          </div>
          <div className="min-w-0">
            <p className="text-sm font-semibold text-foreground truncate">{relay.name}</p>
            <p className="text-xs text-muted font-mono truncate">
              {relay.backend.toUpperCase()} · {relay.host}
              {relay.backend === "hw584" && ` · ch${relay.channel}`}
            </p>
          </div>
        </div>
        {relay.unlocked && (
          <span className="shrink-0 rounded bg-success/15 text-success px-1.5 py-0.5 text-[10px] font-bold uppercase tracking-wider">
            Open
          </span>
        )}
      </div>

      <div className="flex items-center gap-3 text-xs text-muted">
        <span className="flex items-center gap-1"><Timer size={12} strokeWidth={1.5} /> Holds {relay.hold_secs}s</span>
        <span className={relay.enabled ? "text-success" : "text-muted"}>{relay.enabled ? "Enabled" : "Disabled"}</span>
      </div>

      {relay.last_test_at && (
        <p className={`text-xs flex items-start gap-1.5 ${relay.last_test_ok ? "text-success" : "text-destructive"}`}>
          {relay.last_test_ok ? <CheckCircle size={12} className="mt-px shrink-0" /> : <XCircle size={12} className="mt-px shrink-0" />}
          <span className="truncate">Last test {timeAgo(relay.last_test_at)}: {relay.last_test_msg}</span>
        </p>
      )}

      {/* Testing/editing/deleting can physically pulse a relay or repoint
          which gate it controls, so, same rule as Settings ▸ Hardware's
          manual unlock/lock buttons, these are ABSENT rather than disabled
          for a non-admin (manager) viewer, not just inert. */}
      {canWrite ? (
        <div className="flex items-center gap-1.5 pt-1">
          <Button size="sm" variant="outline" className="flex-1 gap-1.5" onClick={() => onTest(relay.id)} disabled={testing}>
            {testing ? <ZrkLoader size={13} /> : <Wifi size={13} strokeWidth={1.5} />}
            Test
          </Button>
          <Button size="sm" variant="outline" onClick={() => onEdit(relay)}>
            <Pencil size={13} strokeWidth={1.5} />
          </Button>
          <Button size="sm" variant="outline" className="text-destructive hover:text-destructive" onClick={() => onDelete(relay.id)}>
            <Trash2 size={13} strokeWidth={1.5} />
          </Button>
        </div>
      ) : (
        <p className="text-xs text-muted pt-1">View only, ask an administrator to change this relay.</p>
      )}
    </div>
  );
}

/* ── Page ──────────────────────────────────────────────────────────────── */

export function RelaysManager() {
  const auth = useAuth();
  const canWrite = auth.isAdmin;
  const [relays, setRelays] = useState<Relay[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<Relay | null>(null);
  const [testingId, setTestingId] = useState<number | null>(null);
  const { query: search } = usePageSearch();

  const load = useCallback(async () => {
    setError(null);
    try {
      const r = await fetch(`${API_BASE}/api/relays`);
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || `HTTP ${r.status}`);
      setRelays(d.relays ?? []);
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  async function deleteRelay(id: number) {
    if (!confirm("Delete this relay? Cameras assigned to it will fall back to the default door.")) return;
    try {
      const r = await fetch(`${API_BASE}/api/relays/${id}`, { method: "DELETE" });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      load();
    } catch (e) {
      setError(String(e));
    }
  }

  async function testRelay(id: number) {
    setTestingId(id);
    try {
      const r = await fetch(`${API_BASE}/api/relays/${id}/test`, { method: "POST" });
      await r.json().catch(() => ({}));
      load();
    } finally {
      setTestingId(null);
    }
  }

  const filtered = relays.filter((r) => {
    const q = search.trim().toLowerCase();
    if (!q) return true;
    return r.name.toLowerCase().includes(q) || r.host.toLowerCase().includes(q) || r.backend.includes(q);
  });

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-foreground">Relay boards</h2>
          <p className="text-xs text-muted mt-0.5">
            For camera doors only. Assign a board on Cameras ▸ Edit. A ZKTeco
            reader already opens the door wired to it.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" className="gap-1.5" onClick={load}>
            <RefreshCw size={14} strokeWidth={1.5} />
          </Button>
          {canWrite && (
            <Button size="sm" className="gap-1.5" onClick={() => { setEditing(null); setFormOpen(true); }}>
              <Plus size={14} strokeWidth={1.5} />
              Add Relay
            </Button>
          )}
        </div>
      </div>

      {!canWrite && (
        <div className="flex items-start gap-2 px-3 py-2.5 rounded-md bg-accent/60 border border-border text-xs text-muted">
          <ShieldAlert size={14} strokeWidth={1.5} className="shrink-0 mt-0.5" />
          <p>
            Adding, editing, testing or deleting relay hardware is restricted to
            administrators, you can still view the list and see each board&apos;s status.
          </p>
        </div>
      )}

      {error && (
        <div className="bg-destructive/8 border border-destructive/20 text-destructive text-sm px-4 py-3 rounded-md">
          {error}
        </div>
      )}

      {loading ? (
        <PageLoading />
      ) : relays.length === 0 ? (
        <div className="flex flex-col items-center justify-center h-56 text-center bg-card rounded-lg border border-border shadow-card">
          <div className="w-12 h-12 rounded-full bg-accent flex items-center justify-center mb-3">
            <Cpu size={22} strokeWidth={1.5} className="text-muted" />
          </div>
          <p className="text-sm font-semibold text-foreground">No relay hardware added yet</p>
          <p className="text-xs text-muted mt-1">
            Cameras without an assigned relay use the site&apos;s single default door.
          </p>
        </div>
      ) : filtered.length === 0 ? (
        <div className="bg-card rounded-lg border border-border shadow-card p-8 text-center">
          <p className="text-sm text-muted">No relays match &ldquo;{search}&rdquo;.</p>
        </div>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-4">
          {filtered.map((r) => (
            <RelayCard
              key={r.id}
              relay={r}
              onEdit={(rel) => { setEditing(rel); setFormOpen(true); }}
              onDelete={deleteRelay}
              onTest={testRelay}
              testing={testingId === r.id}
              canWrite={canWrite}
            />
          ))}
        </div>
      )}

      <RelayFormDialog
        open={formOpen}
        onClose={() => setFormOpen(false)}
        onSaved={load}
        initial={editing}
      />
    </div>
  );
}
