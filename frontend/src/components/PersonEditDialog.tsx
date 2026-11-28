"use client";

import { useState, useEffect } from "react";
import { CheckCircle, XCircle, Fingerprint, ScanFace } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import { API_BASE as API } from "@/lib/api";
import { Input } from "@/components/ui/input";
import { DESIGNATION_OPTIONS, OTHER_DESIGNATION } from "@/lib/designations";
import { cn } from "@/lib/utils";

interface Zone { id: number; name: string; description: string; }

export function PersonEditDialog({
  open, employeeName, currentZones, currentDesignation, currentCode, hasDevicePin,
  currentStatus, fingerprintEnrolled, zkFaceEnrolled, onClose, onSaved,
}: {
  open: boolean;
  employeeName: string;
  currentZones: Zone[];
  currentDesignation: string;
  currentCode: string;
  hasDevicePin: boolean;
  currentStatus: string;
  fingerprintEnrolled: boolean;
  zkFaceEnrolled: boolean;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [available, setAvailable] = useState<Zone[]>([]);
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [designation, setDesignation] = useState(DESIGNATION_OPTIONS[0] as string);
  const [customDesignation, setCustomDesignation] = useState("");
  const [fullName, setFullName] = useState("");
  const [initialFullName, setInitialFullName] = useState("");
  const [employeeCode, setEmployeeCode] = useState("");
  const [hrmStatus, setHrmStatus] = useState("ACTIVE");
  const [saving, setSaving] = useState(false);
  const [status, setStatus] = useState<{ type: "success" | "error" | null; msg: string }>({ type: null, msg: "" });
  const [readers, setReaders] = useState<{ id: number; serial_number: string; lan_ip?: string }[]>([]);
  const [readerId, setReaderId] = useState<number | null>(null);
  const [enrolling, setEnrolling] = useState<"face" | "fingerprint" | null>(null);

  useEffect(() => {
    if (!open) return;
    setSelectedIds(currentZones.map((z) => z.id));
    setStatus({ type: null, msg: "" });
    const prettyName = employeeName.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
    setFullName(prettyName);
    setInitialFullName(prettyName);
    setEmployeeCode(currentCode);
    setHrmStatus(currentStatus === "INACTIVE" ? "INACTIVE" : "ACTIVE");
    const known = (DESIGNATION_OPTIONS as readonly string[]).includes(currentDesignation);
    if (currentDesignation && known) {
      setDesignation(currentDesignation);
      setCustomDesignation("");
    } else if (currentDesignation) {
      setDesignation(OTHER_DESIGNATION);
      setCustomDesignation(currentDesignation);
    } else {
      setDesignation(DESIGNATION_OPTIONS[0]);
      setCustomDesignation("");
    }
    fetch(`${API}/api/zones`).then((r) => r.json()).then((d) => setAvailable(d.zones ?? [])).catch(() => {});
    fetch(`${API}/api/hrm/devices`, { credentials: "include" })
      .then((r) => r.ok ? r.json() : { devices: [] })
      .then((d) => {
        const rows = (d.devices ?? []) as { id: number; serial_number: string; lan_ip?: string }[];
        setReaders(rows);
        setReaderId(rows[0]?.id ?? null);
      })
      .catch(() => setReaders([]));
  }, [open, employeeName, currentZones, currentDesignation, currentCode, currentStatus]);

  async function enrollOnReader(kind: "face" | "fingerprint") {
    if (!readerId) {
      setStatus({ type: "error", msg: "Add a SpeedFace reader first." });
      return;
    }
    setEnrolling(kind);
    setStatus({ type: null, msg: "" });
    try {
      const r = await fetch(
        `${API}/api/hrm/employees/${encodeURIComponent(employeeName)}/reader-enroll`,
        {
          method: "POST",
          credentials: "include",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ device_id: readerId, kind, fid: 0 }),
        },
      );
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || "Could not start enrollment.");
      setStatus({ type: "success", msg: d.message || "Sent to the reader." });
    } catch (e) {
      setStatus({ type: "error", msg: e instanceof Error ? e.message : "Could not start enrollment." });
    } finally {
      setEnrolling(null);
    }
  }

  async function save() {
    setSaving(true);
    try {
      const resolvedDesignation =
        designation === OTHER_DESIGNATION ? customDesignation.trim() : designation;
      await Promise.all([
        fetch(`${API}/api/employees/${encodeURIComponent(employeeName)}/zones`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ zone_ids: selectedIds }),
        }),
        fetch(`${API}/api/employees/${encodeURIComponent(employeeName)}/designation`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ designation: resolvedDesignation }),
        }),
        fetch(`${API}/api/hrm/employees/${encodeURIComponent(employeeName)}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ employee_code: employeeCode.trim() || undefined, status: hrmStatus }),
        }),
      ]);

      // Rename is separate and last: it cascades the identity key (zones,
      // designation, historical logs) server-side, so it must run AFTER the
      // zone/designation values above are already saved under the old key.
      const trimmedName = fullName.trim();
      if (trimmedName && trimmedName !== initialFullName.trim()) {
        const r = await fetch(`${API}/api/employees/${encodeURIComponent(employeeName)}/rename`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ new_name: trimmedName }),
        });
        if (!r.ok) {
          const d = await r.json().catch(() => ({}));
          throw new Error(d.detail || "Failed to rename person.");
        }
      }

      setStatus({ type: "success", msg: "Saved." });
      setTimeout(() => { onSaved(); onClose(); }, 600);
    } catch (e) {
      setStatus({ type: "error", msg: e instanceof Error ? e.message : "Failed to save changes." });
    } finally {
      setSaving(false);
    }
  }

  const displayName = employeeName.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());

  return (
    <Dialog open={open} onOpenChange={(v) => !v && onClose()}>
      <DialogContent className="max-w-sm">
        <DialogHeader>
          <DialogTitle>Edit Person: {displayName}</DialogTitle>
          <DialogDescription>Update name, role and zone access for this person.</DialogDescription>
        </DialogHeader>
        <div className="space-y-4">
          <div>
            <label className="block text-xs font-medium text-muted mb-1.5">Full Name</label>
            <Input
              value={fullName}
              onChange={(e) => setFullName(e.target.value)}
              placeholder="e.g. John Doe"
            />
          </div>
          <div className="grid grid-cols-2 gap-2">
            <div>
              <label className="block text-xs font-medium text-muted mb-1.5">Employee ID</label>
              <Input value={employeeCode} onChange={(e) => setEmployeeCode(e.target.value)} placeholder="EMP-0001" />
            </div>
            <div>
              <label className="block text-xs font-medium text-muted mb-1.5">Device PIN</label>
              <p className="h-9 flex items-center text-xs text-muted">
                {hasDevicePin ? "Saved on the reader. Not shown." : "Not assigned yet."}
              </p>
            </div>
          </div>
          <div>
            <label className="block text-xs font-medium text-muted mb-1.5">Access status</label>
            <div className="grid grid-cols-2 gap-1.5">
              {(["ACTIVE", "INACTIVE"] as const).map((s) => (
                <button
                  key={s}
                  type="button"
                  onClick={() => setHrmStatus(s)}
                  className={cn(
                    "px-2.5 py-2 rounded text-xs border text-left transition-colors",
                    hrmStatus === s ? "bg-primary/10 border-primary/30 text-primary font-medium"
                      : "bg-card border-border text-foreground hover:bg-accent")}
                >
                  {s === "ACTIVE" ? "Active on ZK devices" : "Inactive (disabled on readers)"}
                </button>
              ))}
            </div>
            <div className="flex flex-wrap gap-2 mt-2 items-center">
              <span
                className={cn(
                  "inline-flex items-center gap-1 text-[10px] px-1.5 py-0.5 rounded",
                  fingerprintEnrolled
                    ? "bg-success/15 text-success"
                    : "bg-amber-500/15 text-amber-700 dark:text-amber-400",
                )}
                title="Enroll fingerprint on the SpeedFace reader. ZRK Access harvests it automatically"
              >
                <Fingerprint size={10} /> {fingerprintEnrolled ? "ZK fingerprint harvested" : "No ZK fingerprint yet"}
              </span>
              <span
                className={cn(
                  "inline-flex items-center gap-1 text-[10px] px-1.5 py-0.5 rounded",
                  zkFaceEnrolled
                    ? "bg-success/15 text-success"
                    : "bg-amber-500/15 text-amber-700 dark:text-amber-400",
                )}
                title="Enroll face on the SpeedFace reader. ZRK Access harvests Type=9 templates via ADMS"
              >
                <ScanFace size={10} /> {zkFaceEnrolled ? "ZK face harvested" : "No ZK face yet"}
              </span>
            </div>
            <p className="text-[11px] text-muted mt-1.5">
              Sends the same command ZKTeco software uses. Stand at the reader after you press a button.
            </p>
            <div className="mt-2 space-y-2">
              <select
                value={readerId ?? ""}
                onChange={(e) => setReaderId(Number(e.target.value) || null)}
                className="w-full rounded border border-border bg-card px-2 py-1.5 text-xs"
              >
                {readers.length === 0 && <option value="">No SpeedFace readers</option>}
                {readers.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.serial_number}{r.lan_ip ? ` · ${r.lan_ip}` : ""}
                  </option>
                ))}
              </select>
              <div className="grid grid-cols-2 gap-1.5">
                <Button type="button" variant="outline" size="sm" disabled={enrolling !== null || !hasDevicePin}
                  onClick={() => enrollOnReader("face")}>
                  <ScanFace size={14} /> {enrolling === "face" ? "Sending…" : "Enroll face"}
                </Button>
                <Button type="button" variant="outline" size="sm" disabled={enrolling !== null || !hasDevicePin}
                  onClick={() => enrollOnReader("fingerprint")}>
                  <Fingerprint size={14} /> {enrolling === "fingerprint" ? "Sending…" : "Enroll finger"}
                </Button>
              </div>
            </div>
          </div>
          <div>
            <label className="block text-xs font-medium text-muted mb-1.5">Status / Designation</label>
            <div className="grid grid-cols-2 gap-1.5">
              {[...DESIGNATION_OPTIONS, OTHER_DESIGNATION].map((d) => {
                const on = designation === d;
                return (
                  <button
                    key={d}
                    type="button"
                    onClick={() => setDesignation(d)}
                    className={cn(
                      "px-2.5 py-2 rounded text-xs border text-left transition-colors",
                      on ? "bg-primary/10 border-primary/30 text-primary font-medium"
                         : "bg-card border-border text-foreground hover:bg-accent")}
                  >
                    {d}
                  </button>
                );
              })}
            </div>
            {designation === OTHER_DESIGNATION && (
              <Input
                className="mt-2"
                value={customDesignation}
                onChange={(e) => setCustomDesignation(e.target.value)}
                placeholder="Enter designation, e.g. Lab Assistant"
              />
            )}
          </div>
          <div>
            <label className="block text-xs font-medium text-muted mb-1.5">
              Zone Access <span className="font-normal">(required for SpeedFace, no zone means no readers)</span>
            </label>
            {available.length === 0 ? (
              <p className="text-sm text-muted text-center py-4">No zones defined yet.</p>
            ) : (
              <div className="grid grid-cols-1 gap-1.5">
                {available.map((zone) => {
                  const checked = selectedIds.includes(zone.id);
                  return (
                    <label
                      key={zone.id}
                      className={`flex items-center gap-3 px-3 py-2.5 rounded-md cursor-pointer border transition-colors ${
                        checked ? "bg-primary/10 border-primary/30 text-primary" : "bg-card border-border hover:bg-accent"
                      }`}
                    >
                      <input type="checkbox" checked={checked} className="accent-primary w-3.5 h-3.5"
                        onChange={() => setSelectedIds((p) => checked ? p.filter((x) => x !== zone.id) : [...p, zone.id])} />
                      <span className="text-sm font-medium">{zone.name}</span>
                    </label>
                  );
                })}
              </div>
            )}
          </div>
          {status.type && (
            <div className={`flex items-center gap-2 px-3 py-2 rounded-md text-sm ${
              status.type === "success" ? "bg-success/10 border border-success/20 text-success"
              : "bg-destructive/10 border border-destructive/20 text-destructive"
            }`}>
              {status.type === "success" ? <CheckCircle size={14} /> : <XCircle size={14} />}
              {status.msg}
            </div>
          )}
          <div className="flex gap-2">
            <Button variant="outline" className="flex-1" onClick={onClose}>Cancel</Button>
            <Button
              className="flex-1"
              onClick={save}
              disabled={saving || !fullName.trim() || (designation === OTHER_DESIGNATION && !customDesignation.trim())}
            >
              {saving ? "Saving…" : "Save Changes"}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
