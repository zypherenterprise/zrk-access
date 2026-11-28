"use client";

import { PageLoading, ZrkLoader } from "@/components/ui/zrk-loader";
import { useState, useEffect, useCallback, useRef } from "react";
import {
  Car, Plus, RefreshCw, Pencil, Trash2, CheckCircle, XCircle,
  ImagePlus, ImageOff, ShieldCheck, ShieldOff, ListChecks,
  ShieldAlert, ClipboardList,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import { FleetKindTabs } from "@/components/FleetKindTabs";
import { API_BASE } from "@/lib/api";
import { usePageSearch } from "@/lib/page-search";
import { ListToolbar } from "@/components/filters/ListToolbar";
import { PaginationBar } from "@/components/filters/PaginationBar";
import { StatusFilterTabs } from "@/components/filters/StatusFilterTabs";
import { timeAgo } from "@/lib/accessLogDisplay";
import {
  VEHICLE_TYPE_OPTIONS, OTHER_VEHICLE_TYPE, formatVehicleStatus,
  type VehicleStatus,
} from "@/lib/vehicleTypes";

/* ── Types ─────────────────────────────────────────────────────────────── */

interface VehicleRow {
  id:               number;
  plate_number:     string;
  plate_normalized: string;
  owner_name:       string;
  vehicle_type:     string;
  color:            string;
  plate_format:     string;
  status:           VehicleStatus;
  notes:            string;
  photo_ext:        string;
  photo_url:        string;
  created_at:       string;
  updated_at:       string;
}

function apiError(data: unknown, fallback: string): string {
  if (!data || typeof data !== "object") return fallback;
  const d = data as { detail?: unknown };
  if (typeof d.detail === "string") return d.detail;
  return fallback;
}

/* ── Add / Edit dialog ─────────────────────────────────────────────────── */

interface FormProps {
  open:     boolean;
  onClose:  () => void;
  onSaved:  () => void;
  initial?: VehicleRow | null;
}

function VehicleFormDialog({ open, onClose, onSaved, initial }: FormProps) {
  const [plateNumber, setPlateNumber] = useState("");
  const [ownerName,   setOwnerName]   = useState("");
  const [vehicleType, setVehicleType] = useState<string>(VEHICLE_TYPE_OPTIONS[0]);
  const [customType,  setCustomType]  = useState("");
  const [color,       setColor]       = useState("");
  const [status,      setStatus]      = useState<VehicleStatus>("active");
  const [notes,       setNotes]       = useState("");
  const [saving,      setSaving]      = useState(false);
  const [err,         setErr]         = useState<string | null>(null);

  // Photo, only meaningful once the vehicle exists, same reasoning as the
  // profile-avatar upload being a separate step from account creation.
  const [photoUrl,    setPhotoUrl]    = useState<string>("");
  const [photoBusy,   setPhotoBusy]   = useState(false);
  const [photoErr,    setPhotoErr]    = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const editing = !!initial;
  const knownType = (VEHICLE_TYPE_OPTIONS as readonly string[]).includes(initial?.vehicle_type || "");

  useEffect(() => {
    if (!open) return;
    setPlateNumber(initial?.plate_number ?? "");
    setOwnerName(initial?.owner_name ?? "");
    if (initial?.vehicle_type && !knownType) {
      setVehicleType(OTHER_VEHICLE_TYPE);
      setCustomType(initial.vehicle_type);
    } else {
      setVehicleType(initial?.vehicle_type || VEHICLE_TYPE_OPTIONS[0]);
      setCustomType("");
    }
    setColor(initial?.color ?? "");
    setStatus((initial?.status as VehicleStatus) ?? "active");
    setNotes(initial?.notes ?? "");
    setPhotoUrl(initial?.photo_url ? `${API_BASE}${initial.photo_url}?t=${Date.now()}` : "");
    setPhotoErr(null);
    setErr(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, initial]);

  const resolvedType = vehicleType === OTHER_VEHICLE_TYPE ? customType.trim() : vehicleType;

  async function save() {
    if (!plateNumber.trim()) { setErr("Plate number is required."); return; }
    setSaving(true); setErr(null);
    try {
      const method = editing ? "PATCH" : "POST";
      const url = editing ? `${API_BASE}/api/vehicles/${initial!.id}` : `${API_BASE}/api/vehicles`;
      const res = await fetch(url, {
        method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          plate_number: plateNumber.trim(),
          owner_name:   ownerName.trim(),
          vehicle_type: resolvedType,
          color:        color.trim(),
          status,
          notes:        notes.trim(),
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(apiError(data, "Could not save vehicle."));
      onSaved();
      onClose();
    } catch (e) {
      setErr(String((e as Error).message || e));
    } finally {
      setSaving(false);
    }
  }

  async function uploadPhoto(file: File) {
    if (!initial) return;
    setPhotoBusy(true); setPhotoErr(null);
    try {
      const fd = new FormData();
      fd.append("file", file);
      const res = await fetch(`${API_BASE}/api/vehicles/${initial.id}/photo`, { method: "POST", body: fd });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(apiError(data, "Could not upload photo."));
      setPhotoUrl(`${API_BASE}${data.photo_url}?t=${Date.now()}`);
      onSaved();
    } catch (e) {
      setPhotoErr(String((e as Error).message || e));
    } finally {
      setPhotoBusy(false);
    }
  }

  async function removePhoto() {
    if (!initial) return;
    setPhotoBusy(true); setPhotoErr(null);
    try {
      const res = await fetch(`${API_BASE}/api/vehicles/${initial.id}/photo`, { method: "DELETE" });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(apiError(data, "Could not remove photo."));
      }
      setPhotoUrl("");
      onSaved();
    } catch (e) {
      setPhotoErr(String((e as Error).message || e));
    } finally {
      setPhotoBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(v) => !v && onClose()}>
      <DialogContent className="max-w-md max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{editing ? "Edit Vehicle" : "Add Vehicle"}</DialogTitle>
          <DialogDescription>
            {editing
              ? "Update this vehicle's registration details."
              : "Register a vehicle so it can be authorized at the gate."}
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3">
          {editing && (
            <div className="flex items-center gap-3">
              <div className="w-20 h-20 rounded-md border border-border bg-accent flex items-center justify-center overflow-hidden shrink-0">
                {photoUrl ? (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img src={photoUrl} alt={initial?.plate_number} className="w-full h-full object-cover" />
                ) : (
                  <Car size={24} strokeWidth={1.5} className="text-muted" />
                )}
              </div>
              <div className="flex-1 space-y-1.5">
                <input
                  ref={fileInputRef}
                  type="file"
                  accept="image/*"
                  className="hidden"
                  onChange={(e) => {
                    const f = e.target.files?.[0];
                    if (f) uploadPhoto(f);
                    e.target.value = "";
                  }}
                />
                <div className="flex gap-1.5">
                  <Button type="button" variant="outline" size="sm" className="gap-1.5" disabled={photoBusy} onClick={() => fileInputRef.current?.click()}>
                    {photoBusy ? <ZrkLoader size={12} /> : <ImagePlus size={12} />}
                    {photoUrl ? "Replace photo" : "Add photo"}
                  </Button>
                  {photoUrl && (
                    <Button type="button" variant="outline" size="sm" className="gap-1.5 text-destructive" disabled={photoBusy} onClick={removePhoto}>
                      <ImageOff size={12} /> Remove
                    </Button>
                  )}
                </div>
                {photoErr && <p className="text-xs text-destructive">{photoErr}</p>}
              </div>
            </div>
          )}

          <div>
            <label className="block text-xs font-medium text-muted mb-1.5">Plate Number *</label>
            <Input
              value={plateNumber}
              onChange={(e) => setPlateNumber(e.target.value)}
              placeholder="LEB-1234"
              className="font-mono"
            />
            <p className="text-xs text-muted mt-1">
              Spacing and dashes don&apos;t matter, &quot;LEB-1234&quot;, &quot;LEB 1234&quot; and
              &quot;LEB1234&quot; are treated as the same plate.
            </p>
          </div>

          <div>
            <label className="block text-xs font-medium text-muted mb-1.5">Owner Name</label>
            <Input value={ownerName} onChange={(e) => setOwnerName(e.target.value)} placeholder="Full name" />
          </div>

          <div>
            <label className="block text-xs font-medium text-muted mb-1.5">Vehicle Type</label>
            <div className="grid grid-cols-2 gap-1.5">
              {VEHICLE_TYPE_OPTIONS.map((t) => (
                <button
                  key={t}
                  type="button"
                  onClick={() => setVehicleType(t)}
                  className={`px-2.5 py-1.5 rounded-md border text-xs font-medium transition-colors ${
                    vehicleType === t
                      ? "bg-primary text-primary-foreground border-primary"
                      : "bg-card text-foreground border-border hover:bg-accent"
                  }`}
                >
                  {t}
                </button>
              ))}
            </div>
            {vehicleType === OTHER_VEHICLE_TYPE && (
              <Input
                className="mt-1.5"
                value={customType}
                onChange={(e) => setCustomType(e.target.value)}
                placeholder="Enter vehicle type"
              />
            )}
          </div>

          <div>
            <label className="block text-xs font-medium text-muted mb-1.5">Color <span className="font-normal">(optional)</span></label>
            <Input value={color} onChange={(e) => setColor(e.target.value)} placeholder="White" />
          </div>

          <div>
            <label className="block text-xs font-medium text-muted mb-1.5">Status</label>
            <div className="flex items-center border border-border rounded-md overflow-hidden w-fit">
              <button
                type="button"
                onClick={() => setStatus("active")}
                className={`inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium transition-colors ${
                  status === "active" ? "bg-success text-white" : "bg-card text-muted hover:bg-accent"
                }`}
              >
                <ShieldCheck size={13} strokeWidth={2} /> Active
              </button>
              <button
                type="button"
                onClick={() => setStatus("inactive")}
                className={`inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium transition-colors ${
                  status === "inactive" ? "bg-destructive text-white" : "bg-card text-muted hover:bg-accent"
                }`}
              >
                <ShieldOff size={13} strokeWidth={2} /> Inactive
              </button>
            </div>
            <p className="text-xs text-muted mt-1.5">
              {status === "active"
                ? "This vehicle will be authorized for entry once gate recognition is enabled."
                : "This vehicle will be denied entry (registered, but not currently allowed)."}
            </p>
          </div>

          <div>
            <label className="block text-xs font-medium text-muted mb-1.5">Notes <span className="font-normal">(optional)</span></label>
            <textarea
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              rows={2}
              placeholder="Any additional detail about this vehicle or owner"
              className="w-full rounded-md border border-border bg-card px-2.5 py-2 text-sm text-foreground focus:outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary transition-colors resize-none"
            />
          </div>

          {err && (
            <p className="text-xs text-destructive flex items-center gap-1.5">
              <XCircle size={13} /> {err}
            </p>
          )}

          <div className="flex gap-2 pt-1">
            <Button variant="outline" className="flex-1" onClick={onClose} disabled={saving}>Cancel</Button>
            <Button className="flex-1" onClick={save} disabled={saving}>
              {saving
                ? <><ZrkLoader size={16} onPrimary /> Saving…</>
                : <><CheckCircle size={14} /> {editing ? "Save Changes" : "Add Vehicle"}</>
              }
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}

/* ── Vehicle Card ──────────────────────────────────────────────────────── */

interface CardProps {
  vehicle:  VehicleRow;
  onEdit:   (v: VehicleRow) => void;
  onDelete: (id: number) => void;
  deleting: boolean;
}

function VehicleCard({ vehicle, onEdit, onDelete, deleting }: CardProps) {
  const [confirmDel, setConfirmDel] = useState(false);
  const active = vehicle.status !== "inactive";

  return (
    <div className="bg-card rounded-lg border border-border shadow-card overflow-hidden">
      <div className="relative h-32 bg-accent flex items-center justify-center overflow-hidden">
        {vehicle.photo_url ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img src={`${API_BASE}${vehicle.photo_url}?w=320`} alt={vehicle.plate_number} className="w-full h-full object-cover" />
        ) : (
          <Car size={28} strokeWidth={1} className="text-muted" />
        )}
        <div className="absolute top-2 right-2">
          <span className={`inline-flex items-center gap-1 text-[10px] px-2 py-0.5 rounded-full font-medium text-white ${
            active ? "bg-success/90" : "bg-destructive/90"
          }`}>
            {formatVehicleStatus(vehicle.status)}
          </span>
        </div>
        {!vehicle.plate_format && (
          <div className="absolute top-2 left-2" title="Plate shape not recognized as a known Pakistani format, still registered, just informational.">
            <span className="bg-black/50 text-white text-[10px] px-1.5 py-0.5 rounded">Unverified format</span>
          </div>
        )}
      </div>

      <div className="p-4">
        <div className="flex items-start justify-between mb-2">
          <div className="min-w-0">
            <p className="text-sm font-semibold text-foreground font-mono truncate">{vehicle.plate_number}</p>
            <p className="text-xs text-muted truncate">{vehicle.owner_name || "No owner listed"}</p>
          </div>
          <div className="flex items-center gap-1 shrink-0 ml-2">
            <button
              onClick={() => onEdit(vehicle)}
              className="p-1.5 rounded-md text-muted hover:text-foreground hover:bg-accent transition-colors"
              title="Edit"
            >
              <Pencil size={13} strokeWidth={1.5} />
            </button>
            <button
              onClick={() => {
                if (confirmDel) { onDelete(vehicle.id); setConfirmDel(false); }
                else { setConfirmDel(true); setTimeout(() => setConfirmDel(false), 3000); }
              }}
              disabled={deleting}
              className={`p-1.5 rounded-md transition-colors disabled:opacity-50 ${
                confirmDel
                  ? "text-white bg-destructive hover:bg-destructive/90"
                  : "text-muted hover:text-destructive hover:bg-destructive/10"
              }`}
              title={confirmDel ? "Click again to confirm" : "Remove"}
            >
              {deleting
                ? <ZrkLoader size={14} />
                : <Trash2 size={13} strokeWidth={1.5} />}
            </button>
          </div>
        </div>

        <div className="grid grid-cols-2 gap-2 mt-3 pt-3 border-t border-border text-xs">
          <div>
            <p className="text-[10px] text-muted uppercase tracking-wide font-semibold">Type</p>
            <p className="font-medium text-foreground mt-0.5 truncate">{vehicle.vehicle_type || "-"}</p>
          </div>
          <div>
            <p className="text-[10px] text-muted uppercase tracking-wide font-semibold">Color</p>
            <p className="font-medium text-foreground mt-0.5 truncate">{vehicle.color || "-"}</p>
          </div>
        </div>
      </div>
    </div>
  );
}

/* ── Activity tab (ANPR event history, Phase 6/7) ─────────────────────── */

type VehicleDecision = "authorized" | "denied" | "unauthorized" | "review_required";

interface VehicleEventRow {
  id:               number;
  plate_number:     string;
  plate_normalized: string;
  decision:         VehicleDecision;
  confidence:       number;
  agreement:        number;
  owner_name:       string;
  vehicle_type:     string;
  reason:           string;
  plate_image_url:  string;
  scene_image_url:  string;
  gate:             string;
  timestamp:        string;
}

const DECISION_CONFIG: Record<VehicleDecision, { label: string; className: string; Icon: React.ElementType }> = {
  authorized:      { label: "Authorized",     className: "bg-success/90 text-white",     Icon: ShieldCheck },
  denied:          { label: "Denied",         className: "bg-orange-500/90 text-white",  Icon: ShieldOff },
  unauthorized:    { label: "Unauthorized",   className: "bg-destructive/90 text-white",  Icon: XCircle },
  review_required: { label: "Needs Review",   className: "bg-yellow-500/90 text-white",   Icon: ShieldAlert },
};

const EVENT_PAGE_SIZE = 24;

const EVENT_STATUS_OPTIONS: { value: string; label: string }[] = [
  { value: "",                 label: "All" },
  { value: "authorized",       label: "Authorized" },
  { value: "denied",           label: "Denied" },
  { value: "unauthorized",     label: "Unauthorized" },
  { value: "review_required",  label: "Needs Review" },
];

function VehicleActivityTab() {
  const { query: search } = usePageSearch();
  const [events,   setEvents]   = useState<VehicleEventRow[]>([]);
  const [total,    setTotal]    = useState(0);
  const [page,     setPage]     = useState(0);
  const [decision, setDecision] = useState("");
  const [loading,  setLoading]  = useState(true);
  const [error,    setError]    = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true); setError(null);
    try {
      const params = new URLSearchParams({
        limit:  String(EVENT_PAGE_SIZE),
        offset: String(page * EVENT_PAGE_SIZE),
      });
      if (decision) params.set("decision", decision);
      if (search) params.set("search", search);
      const res = await fetch(`${API_BASE}/api/vehicles/events?${params.toString()}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      setEvents(data.items ?? []);
      setTotal(data.total ?? 0);
    } catch (err) {
      setError(String(err));
    } finally {
      setLoading(false);
    }
  }, [page, decision, search]);

  useEffect(() => { load(); }, [load]);
  useEffect(() => { setPage(0); }, [decision, search]);

  const totalPages = Math.max(1, Math.ceil(total / EVENT_PAGE_SIZE));
  const rangeStart = total === 0 ? 0 : page * EVENT_PAGE_SIZE + 1;
  const rangeEnd = Math.min(total, (page + 1) * EVENT_PAGE_SIZE);

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <StatusFilterTabs value={decision} options={EVENT_STATUS_OPTIONS} onChange={setDecision} />
        <Button variant="outline" size="sm" onClick={load} className="gap-1.5">
          <RefreshCw size={13} strokeWidth={1.5} /> Refresh
        </Button>
      </div>

      {error && (
        <div className="bg-destructive/8 border border-destructive/20 text-destructive text-sm px-4 py-3 rounded-md">
          {error}
        </div>
      )}

      {!loading && total > 0 && (
        <PaginationBar page={page} totalPages={totalPages} onPageChange={setPage}
          summary={`Showing ${rangeStart}–${rangeEnd} of ${total}`} />
      )}

      {loading ? (
        <PageLoading />
      ) : events.length === 0 ? (
        <div className="flex flex-col items-center justify-center h-56 text-center bg-card rounded-lg border border-border shadow-card">
          <div className="w-12 h-12 rounded-full bg-accent flex items-center justify-center mb-3">
            <ClipboardList size={22} strokeWidth={1.5} className="text-muted" />
          </div>
          <p className="text-sm font-semibold text-foreground">No vehicle events yet</p>
          <p className="text-xs text-muted mt-1">Events appear here once a camera with Vehicle detection enabled reads a plate.</p>
        </div>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-4">
          {events.map((ev) => {
            const cfg = DECISION_CONFIG[ev.decision];
            const Icon = cfg.Icon;
            return (
              <div key={ev.id} className="bg-card rounded-lg border border-border shadow-card overflow-hidden">
                <div className="relative h-28 bg-accent flex items-center justify-center overflow-hidden">
                  {ev.scene_image_url ? (
                    // eslint-disable-next-line @next/next/no-img-element
                    <img src={`${API_BASE}${ev.scene_image_url}?w=400`} alt={ev.plate_number} className="w-full h-full object-cover" />
                  ) : (
                    <Car size={26} strokeWidth={1} className="text-muted" />
                  )}
                  <div className="absolute top-2 right-2">
                    <span className={`inline-flex items-center gap-1 text-[10px] px-2 py-0.5 rounded-full font-medium ${cfg.className}`}>
                      <Icon size={11} strokeWidth={2} /> {cfg.label}
                    </span>
                  </div>
                </div>
                <div className="p-3">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <p className="text-sm font-semibold text-foreground font-mono truncate">{ev.plate_number}</p>
                      <p className="text-xs text-muted truncate">{ev.owner_name || "Not registered"}</p>
                    </div>
                    <p className="text-[10px] text-muted whitespace-nowrap shrink-0">{timeAgo(ev.timestamp)}</p>
                  </div>
                  {ev.reason && (
                    <p className="text-[11px] text-muted mt-2 leading-snug">{ev.reason}</p>
                  )}
                  <div className="flex items-center justify-between mt-2 pt-2 border-t border-border text-[10px] text-muted">
                    <span>{ev.gate || "-"}</span>
                    <span>{Math.round((ev.confidence || 0) * 100)}% OCR</span>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {!loading && total > 0 && (
        <PaginationBar page={page} totalPages={totalPages} onPageChange={setPage}
          summary={`Showing ${rangeStart}–${rangeEnd} of ${total}`} />
      )}
    </div>
  );
}

/* ── Page ──────────────────────────────────────────────────────────────── */

export default function VehiclesPage() {
  const { query: search } = usePageSearch();
  const [tab,      setTab]      = useState<"registry" | "activity">("registry");
  const [vehicles, setVehicles] = useState<VehicleRow[]>([]);
  const [loading,  setLoading]  = useState(true);
  const [error,    setError]    = useState<string | null>(null);
  const [formOpen, setFormOpen] = useState(false);
  const [editing,  setEditing]  = useState<VehicleRow | null>(null);
  const [deleting, setDeleting] = useState<number | null>(null);

  const load = useCallback(async () => {
    setLoading(true); setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/vehicles`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      setVehicles(data.vehicles ?? []);
    } catch (err) {
      setError(String(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  async function deleteVehicle(id: number) {
    setDeleting(id);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/vehicles/${id}`, { method: "DELETE" });
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        setError(apiError(d, "Could not delete vehicle."));
        return;
      }
      await load();
    } catch {
      setError("Network error while deleting vehicle.");
    } finally {
      setDeleting(null);
    }
  }

  const filtered = vehicles.filter((v) => {
    if (!search) return true;
    const q = search.toLowerCase();
    return (
      v.plate_number.toLowerCase().includes(q)
      || v.plate_normalized.toLowerCase().includes(q)
      || v.owner_name.toLowerCase().includes(q)
      || v.vehicle_type.toLowerCase().includes(q)
      || v.color.toLowerCase().includes(q)
    );
  });

  const activeCount = vehicles.filter((v) => v.status !== "inactive").length;
  const inactiveCount = vehicles.length - activeCount;

  return (
    <div className="page-shell">
      <div className="page-header">
        <div>
          <h1 className="page-title">Fleet</h1>
          <p className="page-subtitle">
            {tab === "registry" ? (
              loading ? "Loading…" : (
                <>
                  Vehicles , {" "}
                  <span className="text-success font-medium">{activeCount} active</span>
                  {inactiveCount > 0 && <> · <span className="text-destructive font-medium">{inactiveCount} inactive</span></>}
                  {" "}· {vehicles.length} registered
                </>
              )
            ) : "Gate entry decisions made by the vehicle detection pipeline."}
          </p>
        </div>
        {tab === "registry" && (
          <div className="flex items-center gap-2">
            <Button variant="outline" size="sm" onClick={load} className="gap-1.5">
              <RefreshCw size={13} strokeWidth={1.5} />
              Refresh
            </Button>
            <Button size="sm" onClick={() => { setEditing(null); setFormOpen(true); }} className="gap-1.5">
              <Plus size={14} strokeWidth={1.5} />
              Add Vehicle
            </Button>
          </div>
        )}
      </div>

      <FleetKindTabs active="vehicles" />

      <div className="flex items-center border border-border rounded-md overflow-hidden w-fit">
        <button
          type="button"
          onClick={() => setTab("registry")}
          className={`inline-flex items-center gap-1.5 px-3.5 py-2 text-xs font-medium transition-colors ${
            tab === "registry" ? "bg-primary text-primary-foreground" : "bg-card text-muted hover:bg-accent"
          }`}
        >
          <Car size={13} strokeWidth={1.5} /> Registry
        </button>
        <button
          type="button"
          onClick={() => setTab("activity")}
          className={`inline-flex items-center gap-1.5 px-3.5 py-2 text-xs font-medium transition-colors ${
            tab === "activity" ? "bg-primary text-primary-foreground" : "bg-card text-muted hover:bg-accent"
          }`}
        >
          <ListChecks size={13} strokeWidth={1.5} /> Activity
        </button>
      </div>

      {tab === "registry" && !loading && (
        <ListToolbar placeholder="Search vehicles by plate, owner, type, or color…" />
      )}
      {tab === "activity" && (
        <ListToolbar placeholder="Search events by plate or owner…" />
      )}

      {tab === "registry" ? (
        <>
          {error && (
            <div className="bg-destructive/8 border border-destructive/20 text-destructive text-sm px-4 py-3 rounded-md">
              {error}
            </div>
          )}

          {loading ? (
            <PageLoading />
          ) : vehicles.length === 0 ? (
            <div className="flex flex-col items-center justify-center h-56 text-center bg-card rounded-lg border border-border shadow-card">
              <div className="w-12 h-12 rounded-full bg-accent flex items-center justify-center mb-3">
                <Car size={22} strokeWidth={1.5} className="text-muted" />
              </div>
              <p className="text-sm font-semibold text-foreground">No vehicles registered</p>
              <p className="text-xs text-muted mt-1">Click &quot;Add Vehicle&quot; to register your first vehicle.</p>
            </div>
          ) : filtered.length === 0 ? (
            <div className="bg-card rounded-lg border border-border shadow-card p-8 text-center">
              <p className="text-sm text-muted">No vehicles match &ldquo;{search}&rdquo;.</p>
            </div>
          ) : (
            <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4">
              {filtered.map((v) => (
                <VehicleCard
                  key={v.id}
                  vehicle={v}
                  onEdit={(row) => { setEditing(row); setFormOpen(true); }}
                  onDelete={deleteVehicle}
                  deleting={deleting === v.id}
                />
              ))}
            </div>
          )}
        </>
      ) : (
        <VehicleActivityTab />
      )}

      <VehicleFormDialog
        open={formOpen}
        onClose={() => setFormOpen(false)}
        onSaved={load}
        initial={editing}
      />
    </div>
  );
}
