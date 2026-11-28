"use client";

import { PageLoading, ZrkLoader } from "@/components/ui/zrk-loader";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import {
  MoreVertical, Plus, Radar,
  RefreshCw, Server, Wifi,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { API_BASE } from "@/lib/api";
import { LIVE_FETCH } from "@/lib/live-fetch";
import { usePageSearch } from "@/lib/page-search";
import { ListToolbar } from "@/components/filters/ListToolbar";
import { useAuth } from "@/lib/auth-context";
import { timeAgo } from "@/lib/accessLogDisplay";
import { toast } from "@/lib/toast";
import {
  SPEEDFACE_MODEL,
  ZK_COMM_KEY_DEFAULT,
  ZK_TCP_PORT,
} from "@/lib/zkDeviceCode";

interface Zone { id: number; name: string; }

interface HealthSummary {
  users?: number | null;
  faces?: number | null;
  fingers?: number | null;
  records?: number | null;
}

interface DeviceRow {
  id: number;
  serial_number: string;
  model?: string;
  lan_ip: string | null;
  zk_port: number;
  zk_comm_key?: number;
  zone_id: number | null;
  status: string;
  last_seen_at: string | null;
  last_health_at: string | null;
  firmware: string | null;
  platform?: string | null;
  fp_version?: string | null;
  device_time_at?: string | null;
  healthSummary?: HealthSummary | null;
  online: boolean;
  location: { id: number; name: string } | null;
}

interface DiscoveredDevice {
  ip: string;
  port: number;
  serial: string | null;
  mac: string | null;
  firmware: string | null;
  platform: string | null;
  ok: boolean;
  error: string | null;
  already_added: boolean;
  existing_id: number | null;
}

const DEVICE_OPS: { op: string; label: string; danger?: boolean }[] = [
  { op: "RETRIEVE", label: "Retrieve from device" },
  { op: "ENABLE_ADMS", label: "Use this app as ADMS" },
  { op: "SET_TIME", label: "Set time" },
  { op: "BACKUP", label: "Backup" },
  { op: "RESTART", label: "Restart" },
  { op: "FORMAT", label: "Format device", danger: true },
];

function healthLine(d: DeviceRow): string {
  const bits: string[] = [];
  const s = d.healthSummary;
  if (s) {
    if (s.users != null) bits.push(`${s.users} users`);
    if (s.faces != null) bits.push(`${s.faces} faces`);
    if (s.fingers != null) bits.push(`${s.fingers} fingers`);
    if (s.records != null) bits.push(`${s.records} punches`);
  }
  if (d.firmware) bits.push(d.firmware);
  return bits.join(" · ");
}

function apiError(data: unknown, fallback: string): string {
  if (!data || typeof data !== "object") return fallback;
  const d = data as { detail?: unknown };
  return typeof d.detail === "string" ? d.detail : fallback;
}

function looksLikeDockerSubnet(subnet: string): boolean {
  return /^172\.(1[6-9]|2\d|3[0-1])\./.test(subnet) || subnet.startsWith("127.");
}

export default function HrmDevicesPage() {
  const auth = useAuth();
  const canWrite = auth.can("hrm.manage");
  const { query: search } = usePageSearch();
  const [devices, setDevices] = useState<DeviceRow[]>([]);
  const [zones, setZones] = useState<Zone[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<DeviceRow | null>(null);
  const [viewingId, setViewingId] = useState<number | null>(null);
  const [busyOp, setBusyOp] = useState<string | null>(null);
  const [menuFor, setMenuFor] = useState<number | null>(null);
  const [refreshingHealth, setRefreshingHealth] = useState(false);
  const didLiveHealth = useRef(false);

  function reportAction(ok: boolean, text: string) {
    const msg = (text || "").trim();
    if (!msg) return;
    if (ok) {
      setError(null);
      toast.success(msg);
    } else {
      toast.error(msg);
    }
  }

  const load = useCallback(async () => {
    try {
      const [dRes, zRes] = await Promise.all([
        fetch(`${API_BASE}/api/hrm/devices`, LIVE_FETCH),
        fetch(`${API_BASE}/api/zones`, LIVE_FETCH),
      ]);
      const d = await dRes.json();
      const z = await zRes.json();
      if (!dRes.ok) throw new Error(apiError(d, `HTTP ${dRes.status}`));
      setDevices(d.devices ?? []);
      setZones(z.zones ?? []);
      setError(null);
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    const id = setInterval(load, 20_000);
    return () => clearInterval(id);
  }, [load]);
  useEffect(() => {
    if (formOpen) setMenuFor(null);
  }, [formOpen]);

  const refreshHealth = useCallback(async (silent = false) => {
    if (!silent) setRefreshingHealth(true);
    try {
      const r = await fetch(`${API_BASE}/api/hrm/devices/refresh-health`, {
        ...LIVE_FETCH,
        method: "POST",
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(apiError(d, `HTTP ${r.status}`));
      if (Array.isArray(d.devices)) setDevices(d.devices);
      const n = (d.updated || []).length;
      const failed = (d.failed || []).length;
      if (!silent) {
        if (n === 0 && failed === 0) {
          toast.info("No readers with a LAN address to check.");
        } else {
          toast.success(
            failed
              ? `Health from ${n} reader${n === 1 ? "" : "s"}. ${failed} did not answer.`
              : `Health updated for ${n} reader${n === 1 ? "" : "s"}.`,
          );
        }
      }
    } catch (e) {
      if (!silent) toast.error(String(e));
    } finally {
      if (!silent) setRefreshingHealth(false);
    }
  }, []);

  useEffect(() => {
    if (loading || didLiveHealth.current || devices.length === 0) return;
    didLiveHealth.current = true;
    refreshHealth(true);
  }, [loading, devices.length, refreshHealth]);

  async function liveHealth(deviceId: number) {
    setBusyOp(`${deviceId}:HEALTH`);
    try {
      const r = await fetch(`${API_BASE}/api/hrm/devices/${deviceId}/health`, {
        ...LIVE_FETCH,
        method: "POST",
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(apiError(d, `HTTP ${r.status}`));
      if (d.device) {
        setDevices((prev) => prev.map((row) => (row.id === deviceId ? { ...row, ...d.device } : row)));
      } else {
        load();
      }
      reportAction(true, d.message || "Probe finished.");
    } catch (e) {
      reportAction(false, e instanceof Error ? e.message : String(e));
    } finally {
      setBusyOp(null);
    }
  }

  async function runAction(deviceId: number, op: string) {
    if (op === "FORMAT") {
      const ok = confirm(
        "Format this reader? Every person on the device is deleted, then the app roster is written back. Adding a device never does this.",
      );
      if (!ok) return;
    }
    if (op === "RETRIEVE") {
      const ok = confirm(
        "Copy people and fingerprints from this reader into the app? People already in the app are left as they are. The reader is not cleared.",
      );
      if (!ok) return;
    }
    setBusyOp(`${deviceId}:${op}`);
    try {
      const r = await fetch(`${API_BASE}/api/hrm/devices/${deviceId}/action`, {
        ...LIVE_FETCH,
        method: "POST",
        headers: { ...LIVE_FETCH.headers, "Content-Type": "application/json" },
        body: JSON.stringify({ op }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(apiError(d, `HTTP ${r.status}`));
      if (d.device) {
        setDevices((prev) => prev.map((row) => (row.id === deviceId ? { ...row, ...d.device } : row)));
      } else {
        load();
      }
      reportAction(true, d.message || "Done.");
    } catch (e) {
      reportAction(false, e instanceof Error ? e.message : String(e));
    } finally {
      setBusyOp(null);
    }
  }

  async function remove(id: number) {
    if (!confirm("Remove this SpeedFace-V5L from ZRK Access? The physical reader is unchanged.")) return;
    const r = await fetch(`${API_BASE}/api/hrm/devices/${id}`, { method: "DELETE", ...LIVE_FETCH });
    if (!r.ok) {
      const d = await r.json().catch(() => ({}));
      toast.error(apiError(d, `HTTP ${r.status}`));
      return;
    }
    toast.success("Reader removed from ZRK Access.");
    if (viewingId === id) setViewingId(null);
    load();
  }

  const filtered = devices.filter((d) => {
    const q = search.trim().toLowerCase();
    if (!q) return true;
    return (
      d.serial_number.toLowerCase().includes(q)
      || (d.lan_ip || "").toLowerCase().includes(q)
      || (d.location?.name || "").toLowerCase().includes(q)
      || (d.model || "").toLowerCase().includes(q)
    );
  });

  const viewing = viewingId != null
    ? (devices.find((d) => d.id === viewingId) ?? null)
    : null;

  function openView(d: DeviceRow) {
    setMenuFor(null);
    setViewingId(d.id);
  }

  function openEdit(d: DeviceRow | null) {
    setMenuFor(null);
    setViewingId(null);
    setEditing(d);
    setFormOpen(true);
  }

  function openAdd() {
    setMenuFor(null);
    setViewingId(null);
    setEditing(null);
    setFormOpen(true);
  }

  return (
    <div className="page-shell">
      <div className="page-header">
        <div>
          <h1 className="page-title">SpeedFace-V5L</h1>
          <p className="page-subtitle">
            The app is the roster. Adding a reader registers it and pushes that roster.
            It does not format the reader. Only Format device does. Probe reads live
            status and checks that punches can be pulled. Retrieve copies people off
            the reader into the app.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button
            variant="outline"
            size="sm"
            className="gap-1.5"
            onClick={() => { load(); refreshHealth(false); }}
            disabled={refreshingHealth}
          >
            {refreshingHealth ? <ZrkLoader size={13} /> : <RefreshCw size={13} strokeWidth={1.5} />}
            Refresh
          </Button>
          {canWrite && (
            <Button size="sm" className="gap-1.5" onClick={openAdd}>
              <Plus size={14} strokeWidth={1.5} />
              Add Device
            </Button>
          )}
        </div>
      </div>

      {!loading && <ListToolbar placeholder="Search by serial, IP, or zone…" />}

      {error && (
        <div className="bg-destructive/8 border border-destructive/20 text-destructive text-sm px-4 py-3 rounded-md">
          {error}
        </div>
      )}

      {loading ? (
        <PageLoading />
      ) : filtered.length === 0 ? (
        <div className="flex flex-col items-center justify-center h-56 text-center bg-card rounded-lg border border-border shadow-card">
          <div className="w-12 h-12 rounded-full bg-accent flex items-center justify-center mb-3">
            <Server size={22} strokeWidth={1.5} className="text-muted" />
          </div>
          <p className="text-sm font-medium text-foreground">
            {search ? `No devices match “${search}”` : "No SpeedFace-V5L readers yet"}
          </p>
          <p className="text-xs text-muted mt-1 max-w-sm">
            Scan the local network to find readers on TCP 4370 and read each hardware serial.
          </p>
          {canWrite && !search && (
            <Button size="sm" className="mt-3 gap-1.5" onClick={openAdd}>
              <Radar size={13} strokeWidth={1.5} />
              Scan network
            </Button>
          )}
        </div>
      ) : (
        <div className="bg-card rounded-lg border border-border shadow-card overflow-hidden">
          <div className="table-scroll">
            <table className="w-full text-sm min-w-[720px]">
              <thead>
                <tr className="bg-accent/70 border-b border-border">
                  <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">ID</th>
                  <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Device</th>
                  <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">LAN</th>
                  <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Zone</th>
                  <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Status</th>
                  <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Health</th>
                  {canWrite && (
                    <th className="h-10 w-12 px-2">
                      <span className="sr-only">Actions</span>
                    </th>
                  )}
                </tr>
              </thead>
              <tbody>
                {filtered.map((d) => (
                  <tr
                    key={d.id}
                    className="border-b border-border last:border-0 hover:bg-accent transition-colors cursor-pointer"
                    onClick={() => openView(d)}
                  >
                    <td className="px-4 py-3 font-mono text-xs text-muted">{d.id}</td>
                    <td className="px-4 py-3">
                      <p className="font-mono text-sm font-medium text-foreground">{d.serial_number}</p>
                      <p className="text-[10px] text-muted">
                        {d.model || SPEEDFACE_MODEL} · port {d.zk_port}
                      </p>
                    </td>
                    <td className="px-4 py-3 font-mono text-xs">{d.lan_ip || "-"}</td>
                    <td className="px-4 py-3 text-xs">{d.location?.name || <span className="text-muted italic">Unassigned</span>}</td>
                    <td className="px-4 py-3">
                      <span className={`inline-flex items-center gap-1 text-[11px] font-medium px-1.5 py-0.5 rounded ${
                        d.online ? "bg-success/10 text-success" : "bg-accent text-muted"
                      }`}>
                        <Wifi size={10} /> {d.online ? "Online" : (d.status || "Offline")}
                      </span>
                      {d.last_seen_at && (
                        <p className="text-[10px] text-muted mt-0.5">{timeAgo(d.last_seen_at)}</p>
                      )}
                    </td>
                    <td className="px-4 py-3 text-xs">
                      {healthLine(d) ? (
                        <p className="text-foreground">{healthLine(d)}</p>
                      ) : (
                        <p className="text-muted italic">Not checked yet</p>
                      )}
                      {d.last_health_at && (
                        <p className="text-[10px] text-muted mt-0.5">Checked {timeAgo(d.last_health_at)}</p>
                      )}
                    </td>
                    {canWrite && (
                      <td className="px-2 py-3" onClick={(e) => e.stopPropagation()}>
                        <DeviceActionsMenu
                          open={menuFor === d.id}
                          onOpenChange={(next) => setMenuFor(next ? d.id : null)}
                          busy={busyOp != null && busyOp.split(":")[0] === String(d.id)}
                          onView={() => openView(d)}
                          onEdit={() => openEdit(d)}
                          onProbe={() => { setMenuFor(null); liveHealth(d.id); }}
                          onAction={(op) => { setMenuFor(null); runAction(d.id, op); }}
                          onRemove={() => { setMenuFor(null); remove(d.id); }}
                        />
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      <DeviceViewDialog
        device={viewing}
        busyKey={
          viewing != null && busyOp != null && busyOp.startsWith(`${viewing.id}:`)
            ? busyOp.slice(String(viewing.id).length + 1)
            : null
        }
        canWrite={canWrite}
        onClose={() => setViewingId(null)}
        onHealth={() => viewing && liveHealth(viewing.id)}
        onAction={(op) => viewing && runAction(viewing.id, op)}
        onEdit={() => viewing && openEdit(viewing)}
      />

      <DeviceForm
        open={formOpen}
        zones={zones}
        initial={editing}
        onClose={() => setFormOpen(false)}
        onSaved={() => {
          const id = editing?.id ?? null;
          setFormOpen(false);
          void load().then(() => {
            if (id != null) setViewingId(id);
          });
        }}
      />
    </div>
  );
}

function DeviceActionsMenu({
  open, onOpenChange, busy, onView, onEdit, onProbe, onAction, onRemove,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  busy: boolean;
  onView: () => void;
  onEdit: () => void;
  onProbe: () => void;
  onAction: (op: string) => void;
  onRemove: () => void;
}) {
  const btnRef = useRef<HTMLButtonElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<{ top: number; left: number } | null>(null);

  const place = useCallback(() => {
    const el = btnRef.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    const width = 210;
    const height = 360;
    let left = r.right - width;
    if (left < 8) left = 8;
    if (left + width > window.innerWidth - 8) left = window.innerWidth - width - 8;
    let top = r.bottom + 4;
    if (top + height > window.innerHeight - 8) {
      top = Math.max(8, r.top - height - 4);
    }
    setPos({ top, left });
  }, []);

  useLayoutEffect(() => {
    if (!open) {
      setPos(null);
      return;
    }
    place();
  }, [open, place]);

  useEffect(() => {
    if (!open) return;
    const onDoc = (e: MouseEvent) => {
      const t = e.target as Node;
      if (btnRef.current?.contains(t) || panelRef.current?.contains(t)) return;
      onOpenChange(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onOpenChange(false);
    };
    const close = () => onOpenChange(false);
    document.addEventListener("mousedown", onDoc);
    document.addEventListener("keydown", onKey);
    window.addEventListener("resize", close);
    document.addEventListener("scroll", close, true);
    return () => {
      document.removeEventListener("mousedown", onDoc);
      document.removeEventListener("keydown", onKey);
      window.removeEventListener("resize", close);
      document.removeEventListener("scroll", close, true);
    };
  }, [open, onOpenChange]);

  const itemClass =
    "flex w-full items-center px-3 py-2 text-left text-xs text-foreground hover:bg-accent disabled:pointer-events-none disabled:opacity-40";

  return (
    <div className="flex justify-end">
      <Button
        ref={btnRef}
        type="button"
        size="sm"
        variant="ghost"
        className="h-8 w-8 p-0"
        aria-label="Device actions"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => onOpenChange(!open)}
      >
        {busy
          ? <ZrkLoader size={16} />
          : <MoreVertical size={16} strokeWidth={1.5} />}
      </Button>
      {open && pos && createPortal(
        <div
          ref={panelRef}
          role="menu"
          style={{ top: pos.top, left: pos.left }}
          className="fixed z-50 w-52 rounded-md border border-border bg-card py-1 shadow-card"
        >
          <button type="button" role="menuitem" className={itemClass} disabled={busy} onClick={onView}>
            View
          </button>
          <button type="button" role="menuitem" className={itemClass} disabled={busy} onClick={onEdit}>
            Edit
          </button>
          <div className="my-1 border-t border-border" />
          <button type="button" role="menuitem" className={itemClass} disabled={busy} onClick={onProbe}>
            Probe
          </button>
          {DEVICE_OPS.map(({ op, label, danger }) => (
            <button
              key={op}
              type="button"
              role="menuitem"
              className={cn(itemClass, danger && "text-destructive hover:bg-destructive/8")}
              disabled={busy}
              onClick={() => onAction(op)}
            >
              {label}
            </button>
          ))}
          <div className="my-1 border-t border-border" />
          <button
            type="button"
            role="menuitem"
            className={cn(itemClass, "text-destructive hover:bg-destructive/8")}
            disabled={busy}
            onClick={onRemove}
          >
            Remove
          </button>
        </div>,
        document.body,
      )}
    </div>
  );
}

function DetailRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[7.5rem_1fr] gap-2 text-sm py-1.5 border-b border-border last:border-0">
      <dt className="text-xs text-muted pt-0.5">{label}</dt>
      <dd className="text-foreground min-w-0 break-words">{children}</dd>
    </div>
  );
}

function DeviceActionButton({
  label, loading, disabled, onClick, danger,
}: {
  label: string;
  loading: boolean;
  disabled: boolean;
  onClick: () => void;
  danger?: boolean;
}) {
  return (
    <Button
      type="button"
      size="sm"
      variant="outline"
      className={cn("justify-start h-9 text-xs gap-1.5", danger && "text-destructive border-destructive/40")}
      disabled={disabled || loading}
      onClick={onClick}
    >
      {loading ? <ZrkLoader size={12} /> : null}
      {label}
    </Button>
  );
}

function DeviceViewDialog({
  device, busyKey, canWrite, onClose, onHealth, onAction, onEdit,
}: {
  device: DeviceRow | null;
  /** Which action is running for this device (`HEALTH`, `ENABLE_ADMS`, …). */
  busyKey: string | null;
  canWrite: boolean;
  onClose: () => void;
  onHealth: () => void;
  onAction: (op: string) => void;
  onEdit: () => void;
}) {
  const canReach = Boolean(device?.lan_ip);
  const anyBusy = busyKey != null;
  const actionsLocked = anyBusy || !canReach;

  return (
    <Dialog open={device != null} onOpenChange={(v) => !v && onClose()}>
      <DialogContent className="max-w-lg max-h-[90vh] overflow-y-auto">
        {device && (
          <>
            <DialogHeader>
              <DialogTitle>SpeedFace-V5L</DialogTitle>
              <DialogDescription>
                Reader details and device actions. Edit connection settings separately.
              </DialogDescription>
            </DialogHeader>

            <dl className="rounded-md border border-border px-3 py-1">
              <DetailRow label="Serial">
                <span className="font-mono text-sm font-medium">{device.serial_number}</span>
              </DetailRow>
              <DetailRow label="Model">{device.model || SPEEDFACE_MODEL}</DetailRow>
              <DetailRow label="LAN IP">
                <span className="font-mono text-xs">{device.lan_ip || "-"}</span>
              </DetailRow>
              <DetailRow label="Port">
                <span className="font-mono text-xs">{device.zk_port}</span>
              </DetailRow>
              <DetailRow label="Comm Key">
                <span className="text-xs text-muted">Saved. Not shown.</span>
              </DetailRow>
              <DetailRow label="Zone">
                {device.location?.name || <span className="text-muted italic">Unassigned</span>}
              </DetailRow>
              <DetailRow label="Status">
                <span className={device.online ? "text-success" : "text-muted"}>
                  {device.online ? "Online" : (device.status || "Offline")}
                </span>
                {device.last_seen_at ? (
                  <span className="text-xs text-muted"> · seen {timeAgo(device.last_seen_at)}</span>
                ) : null}
              </DetailRow>
              <DetailRow label="Health">
                {healthLine(device) || <span className="text-muted italic">Not checked yet</span>}
                {device.last_health_at ? (
                  <span className="block text-[11px] text-muted mt-0.5">
                    Checked {timeAgo(device.last_health_at)}
                  </span>
                ) : null}
              </DetailRow>
              {device.firmware && (
                <DetailRow label="Firmware">{device.firmware}</DetailRow>
              )}
              {device.device_time_at && (
                <DetailRow label="Device clock">
                  <span className="font-mono text-xs">{device.device_time_at}</span>
                </DetailRow>
              )}
            </dl>

            <div className="rounded-md border border-border overflow-hidden">
              <div className="px-3 py-2 text-xs font-medium text-foreground bg-accent/60">
                Device actions
              </div>
              <div className="p-3 grid grid-cols-1 sm:grid-cols-2 gap-2">
                <DeviceActionButton
                  label="Probe"
                  loading={busyKey === "HEALTH"}
                  disabled={actionsLocked && busyKey !== "HEALTH"}
                  onClick={onHealth}
                />
                {canWrite && DEVICE_OPS.map(({ op, label, danger }) => (
                  <DeviceActionButton
                    key={op}
                    label={label}
                    loading={busyKey === op}
                    disabled={actionsLocked && busyKey !== op}
                    danger={danger}
                    onClick={() => onAction(op)}
                  />
                ))}
              </div>
              <p className="px-3 pb-3 text-[11px] text-muted leading-relaxed">
                Probe updates status and checks that punches can be pulled. It does
                not change people. Retrieve copies people into the app and leaves
                the reader alone. Format is the only action that clears the reader,
                then writes the app roster back.
              </p>
            </div>

            <div className="flex gap-2">
              <Button type="button" variant="outline" className="flex-1" onClick={onClose}>
                Close
              </Button>
              {canWrite && (
                <Button type="button" className="flex-1" onClick={onEdit} disabled={anyBusy}>
                  Edit connection
                </Button>
              )}
            </div>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}

function DeviceForm({
  open, zones, initial, onClose, onSaved,
}: {
  open: boolean;
  zones: Zone[];
  initial: DeviceRow | null;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [lanIp, setLanIp] = useState("");
  const [port, setPort] = useState(String(ZK_TCP_PORT));
  const [commKey, setCommKey] = useState(String(ZK_COMM_KEY_DEFAULT));
  const [zoneId, setZoneId] = useState<string>("");
  const [saving, setSaving] = useState(false);
  const [probing, setProbing] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [probeMsg, setProbeMsg] = useState<{ ok: boolean; text: string } | null>(null);

  const [subnet, setSubnet] = useState("");
  const [scanning, setScanning] = useState(false);
  const [scanTried, setScanTried] = useState(false);
  const [found, setFound] = useState<DiscoveredDevice[]>([]);
  const [scanHint, setScanHint] = useState<string | null>(null);
  const [selected, setSelected] = useState<DiscoveredDevice | null>(null);

  useEffect(() => {
    if (!open) return;
    setLanIp(initial?.lan_ip ?? "");
    setPort(String(initial?.zk_port ?? ZK_TCP_PORT));
    setCommKey(initial ? "" : String(ZK_COMM_KEY_DEFAULT));
    setZoneId(initial?.zone_id ? String(initial.zone_id) : "");
    setErr(null);
    setProbeMsg(null);
    setSubnet("");
    setScanTried(false);
    setFound([]);
    setScanHint(null);
    setSelected(null);
  }, [open, initial]);

  useEffect(() => {
    if (!open || initial) return;
    let cancelled = false;
    (async () => {
      setScanning(true); setErr(null); setScanTried(true); setSelected(null); setProbeMsg(null);
      try {
        const params = new URLSearchParams();
        params.set("comm_key", String(ZK_COMM_KEY_DEFAULT));
        params.set("port", String(ZK_TCP_PORT));
        const r = await fetch(`${API_BASE}/api/hrm/devices/discover?${params}`, LIVE_FETCH);
        const d = await r.json().catch(() => ({}));
        if (cancelled) return;
        if (!r.ok) throw new Error(apiError(d, `HTTP ${r.status}`));
        applyDiscover(d);
      } catch (e) {
        if (!cancelled) {
          setErr(e instanceof Error ? e.message : String(e));
          setFound([]);
        }
      } finally {
        if (!cancelled) setScanning(false);
      }
    })();
    return () => { cancelled = true; };
  }, [open, initial]);

  function applyDiscover(d: {
    devices?: DiscoveredDevice[];
    subnet?: string;
    subnets?: string[];
  }) {
    setFound(d.devices ?? []);
    const ranges = (d.subnets && d.subnets.length > 0) ? d.subnets : (d.subnet ? [d.subnet] : []);
    if (ranges[0]) setSubnet(ranges[0]);
    setScanHint(ranges.length > 1 ? `Scanned ${ranges.join(", ")}` : null);
  }

  async function scanNetwork() {
    setScanning(true); setErr(null); setScanTried(true); setSelected(null); setProbeMsg(null);
    try {
      const params = new URLSearchParams();
      const range = subnet.trim();
      if (range && !looksLikeDockerSubnet(range)) params.set("subnet", range);
      params.set("comm_key", String(Number(commKey) || 0));
      params.set("port", String(Number(port) || ZK_TCP_PORT));
      const r = await fetch(`${API_BASE}/api/hrm/devices/discover?${params}`, LIVE_FETCH);
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(apiError(d, `HTTP ${r.status}`));
      applyDiscover(d);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
      setFound([]);
    } finally {
      setScanning(false);
    }
  }

  function pick(d: DiscoveredDevice) {
    setSelected(d);
    setLanIp(d.ip);
    setPort(String(d.port || ZK_TCP_PORT));
    setErr(null);
    setProbeMsg(null);
    if (d.already_added) {
      setErr("This reader is already added.");
    } else if (!d.serial) {
      setErr(d.error || "Connected, but no hardware serial. Check Comm Key and scan again.");
    }
  }

  async function probe() {
    const host = (selected?.ip || lanIp).trim();
    if (!host) { setErr("Scan the network and pick a reader first."); return; }
    setProbing(true); setErr(null); setProbeMsg(null);
    try {
      const r = await fetch(`${API_BASE}/api/hrm/devices/probe`, {
        ...LIVE_FETCH,
        method: "POST",
        headers: { ...LIVE_FETCH.headers, "Content-Type": "application/json" },
        body: JSON.stringify({
          lan_ip: host,
          zk_port: Number(port) || ZK_TCP_PORT,
          zk_comm_key: Number(commKey) || 0,
        }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(apiError(d, `HTTP ${r.status}`));
      if (d.success && d.serial) {
        const bits = [`Connected. Hardware SN ${d.serial} on ${host}:${d.port || ZK_TCP_PORT}.`];
        if (d.firmware) bits.push(`Firmware ${d.firmware}.`);
        const sizes = d.sizes && typeof d.sizes === "object" ? d.sizes as Record<string, unknown> : null;
        if (sizes) {
          const used = (k: string) => {
            const v = sizes[k];
            if (typeof v === "number") return v;
            if (v && typeof v === "object" && typeof (v as { used?: unknown }).used === "number") {
              return (v as { used: number }).used;
            }
            return null;
          };
          const users = used("users");
          const faces = used("faces");
          const extra = [users != null ? `${users} users` : null, faces != null ? `${faces} faces` : null].filter(Boolean);
          if (extra.length) bits.push(extra.join(", ") + ".");
        }
        setProbeMsg({ ok: true, text: bits.join(" ") });
        if (selected) {
          setSelected({ ...selected, serial: d.serial, mac: d.mac ?? selected.mac, ok: true, error: null });
        }
      } else {
        setProbeMsg({ ok: false, text: d.error || "No answer on port 4370." });
      }
    } catch (e) {
      setProbeMsg({ ok: false, text: e instanceof Error ? e.message : String(e) });
    } finally {
      setProbing(false);
    }
  }

  async function save() {
    const host = (selected?.ip || lanIp).trim();
    const serial = (selected?.serial || initial?.serial_number || "").trim();
    if (!initial) {
      if (!host) { setErr("Scan the network and pick a reader to add."); return; }
      if (!serial) { setErr("No hardware serial yet. Test the connection, or fix Comm Key and scan again."); return; }
      if (selected?.already_added) { setErr("This reader is already added."); return; }
    } else if (!host) {
      setErr("LAN IP is required so this server can reach the SpeedFace-V5L.");
      return;
    }
    setSaving(true); setErr(null);
    try {
      const r = await fetch(
        initial ? `${API_BASE}/api/hrm/devices/${initial.id}` : `${API_BASE}/api/hrm/devices`,
        {
          ...LIVE_FETCH,
          method: initial ? "PATCH" : "POST",
          headers: { ...LIVE_FETCH.headers, "Content-Type": "application/json" },
          body: JSON.stringify(initial ? {
            lan_ip: host,
            zk_port: Number(port) || ZK_TCP_PORT,
            ...(commKey.trim() ? { zk_comm_key: Number(commKey) || 0 } : {}),
            zone_id: zoneId ? Number(zoneId) : null,
          } : {
            serial_number: serial,
            lan_ip: host,
            zk_port: Number(port) || ZK_TCP_PORT,
            zk_comm_key: Number(commKey) || 0,
            zone_id: zoneId ? Number(zoneId) : null,
          }),
        },
      );
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(apiError(d, `HTTP ${r.status}`));
      onSaved();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  }

  const canAdd = !initial && !!selected?.serial && !selected.already_added;

  return (
    <Dialog open={open} onOpenChange={(v) => !v && onClose()}>
      <DialogContent className="max-w-lg max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{initial ? "Edit connection" : "Add SpeedFace-V5L"}</DialogTitle>
          <DialogDescription>
            {initial
              ? "Update the LAN address, Comm Key, or zone. Serial does not change. Device actions are on the View screen."
              : "Scan the same LAN as this server. Adding a reader registers it. It does not format the reader."}
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          {initial && (
            <div>
              <label className="block text-xs font-medium text-muted mb-1.5">Serial number</label>
              <Input value={initial.serial_number} disabled className="font-mono" />
            </div>
          )}

          {!initial && (
            <div className="rounded-md border border-border overflow-hidden">
              <div className="px-3 py-2 text-xs font-medium text-foreground bg-accent/60 flex items-center gap-1.5">
                <Radar size={13} strokeWidth={1.5} /> Find readers on this network
              </div>
              <div className="p-3 space-y-2 text-xs">
                <div className="grid grid-cols-[1fr_5.5rem] gap-1.5">
                  <Input
                    value={subnet}
                    onChange={(e) => setSubnet(e.target.value)}
                    placeholder="e.g. 192.168.1.0/24"
                    className="font-mono text-xs h-8"
                  />
                  <Input
                    value={commKey}
                    onChange={(e) => setCommKey(e.target.value)}
                    placeholder="Comm Key"
                    className="font-mono text-xs h-8"
                    title="Comm Key"
                  />
                </div>
                <p className="text-muted">
                  Auto-picks the factory LAN (same range as the cameras). Comm Key factory default is {ZK_COMM_KEY_DEFAULT}.
                </p>
                {scanHint && (
                  <p className="text-muted">{scanHint}</p>
                )}
                <Button type="button" size="sm" variant="outline" className="gap-1.5" onClick={scanNetwork} disabled={scanning}>
                  {scanning ? <ZrkLoader size={12} /> : <Radar size={12} />}
                  {scanning ? "Scanning…" : "Scan"}
                </Button>
                {scanning && <p className="text-muted">Probing TCP {port || ZK_TCP_PORT} and reading each hardware serial…</p>}
                {!scanning && scanTried && found.length === 0 && !err && (
                  <p className="text-muted">
                    No ZKTeco readers answered on {subnet || "the factory LAN"}. Check they are
                    powered, on this LAN, and that Comm Key matches.
                  </p>
                )}
                {found.length > 0 && (
                  <div className="space-y-1 max-h-52 overflow-y-auto">
                    {found.map((d) => {
                      const active = selected?.ip === d.ip;
                      return (
                        <button
                          key={d.ip}
                          type="button"
                          onClick={() => pick(d)}
                          className={`w-full flex items-start justify-between gap-2 rounded-md border px-2.5 py-2 text-left transition-colors ${
                            active
                              ? "border-primary bg-primary/8"
                              : "border-border hover:bg-accent"
                          }`}
                        >
                          <span className="min-w-0">
                            <span className="block font-mono text-xs font-medium text-foreground truncate">
                              {d.serial || "Serial unavailable"}
                            </span>
                            <span className="block font-mono text-[10px] text-muted">
                              {d.ip}:{d.port}{d.mac ? ` · ${d.mac}` : ""}
                            </span>
                            {d.error && !d.serial && (
                              <span className="block text-[10px] text-destructive mt-0.5">{d.error}</span>
                            )}
                          </span>
                          <span className="flex items-center gap-1 shrink-0 text-[10px]">
                            {d.already_added && (
                              <span className="px-1.5 py-0.5 rounded bg-accent text-muted">Added</span>
                            )}
                            {d.ok && d.serial && !d.already_added && (
                              <span className="px-1.5 py-0.5 rounded bg-success/15 text-success">Ready</span>
                            )}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            </div>
          )}

          {initial && (
            <>
              <div>
                <label className="block text-xs font-medium text-muted mb-1.5">LAN IP *</label>
                <Input
                  value={lanIp}
                  onChange={(e) => setLanIp(e.target.value)}
                  className="font-mono"
                />
              </div>
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label className="block text-xs font-medium text-muted mb-1.5">Port</label>
                  <Input value={port} onChange={(e) => setPort(e.target.value)} className="font-mono" />
                </div>
                <div>
                  <label className="block text-xs font-medium text-muted mb-1.5">Comm Key</label>
                  <Input
                    value={commKey}
                    onChange={(e) => setCommKey(e.target.value)}
                    type="password"
                    placeholder="Leave blank to keep the saved key"
                    className="font-mono"
                    autoComplete="new-password"
                  />
                  <p className="text-[11px] text-muted mt-1">The saved key is not shown. Type a new one only to replace it.</p>
                </div>
              </div>
            </>
          )}

          <div>
            <label className="block text-xs font-medium text-muted mb-1.5">Zone</label>
            <select
              value={zoneId}
              onChange={(e) => setZoneId(e.target.value)}
              className="w-full h-9 rounded-md border border-border bg-card px-2.5 text-sm"
            >
              <option value="">Unassigned</option>
              {zones.map((z) => <option key={z.id} value={z.id}>{z.name}</option>)}
            </select>
          </div>

          {probeMsg && (
            <p className={`text-xs ${probeMsg.ok ? "text-success" : "text-destructive"}`}>{probeMsg.text}</p>
          )}
          {err && <p className="text-xs text-destructive">{err}</p>}
          <div className="flex gap-2">
            <Button type="button" variant="outline" className="flex-1" onClick={onClose}>Cancel</Button>
            <Button
              type="button"
              variant="outline"
              className="flex-1"
              onClick={probe}
              disabled={probing || !(selected?.ip || lanIp.trim())}
            >
              {probing ? <ZrkLoader size={14} /> : "Test"}
            </Button>
            <Button className="flex-1" onClick={save} disabled={saving || (!initial && !canAdd)}>
              {saving ? <ZrkLoader size={14} /> : (initial ? "Save" : "Add")}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
