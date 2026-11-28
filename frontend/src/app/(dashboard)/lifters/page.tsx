"use client";

import { PageLoading, ZrkLoader } from "@/components/ui/zrk-loader";
import { useState, useEffect, useCallback, useRef } from "react";
import {
  Forklift, Plus, RefreshCw, Pencil, Trash2, CheckCircle, XCircle,
  ImagePlus, ImageOff, ShieldCheck, ShieldOff, ShieldAlert, ListChecks, ClipboardList, QrCode, Printer, MapPin,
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
  LIFTER_TYPE_OPTIONS, OTHER_LIFTER_TYPE, formatLifterStatus,
  type LifterStatus,
} from "@/lib/lifterTypes";

/* ── Types ─────────────────────────────────────────────────────────────── */

interface ZoneRef { id: number; name: string; description: string; }

interface LifterRow {
  id:             number;
  tag_number:     string;
  tag_normalized: string;
  qr_payload:     string;
  name:           string;
  lifter_type:    string;
  status:         LifterStatus;
  notes:          string;
  photo_ext:      string;
  photo_url:      string;
  qrcode_url:     string;
  zones:          ZoneRef[];
  created_at:     string;
  updated_at:     string;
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
  initial?: LifterRow | null;
  zones:    ZoneRef[];
}

function LifterFormDialog({ open, onClose, onSaved, initial, zones }: FormProps) {
  const [name,        setName]        = useState("");
  const [lifterType,  setLifterType]  = useState<string>(LIFTER_TYPE_OPTIONS[0]);
  const [customType,  setCustomType]  = useState("");
  const [status,      setStatus]      = useState<LifterStatus>("active");
  const [notes,       setNotes]       = useState("");
  const [zoneIds,     setZoneIds]     = useState<number[]>([]);
  const [saving,      setSaving]      = useState(false);
  const [err,         setErr]         = useState<string | null>(null);

  // Photo, only meaningful once the lifter exists, same reasoning as the
  // vehicle-photo upload being a separate step from registration.
  const [photoUrl,    setPhotoUrl]    = useState<string>("");
  const [photoBusy,   setPhotoBusy]   = useState(false);
  const [photoErr,    setPhotoErr]    = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const editing = !!initial;
  const knownType = (LIFTER_TYPE_OPTIONS as readonly string[]).includes(initial?.lifter_type || "");

  useEffect(() => {
    if (!open) return;
    setName(initial?.name ?? "");
    if (initial?.lifter_type && !knownType) {
      setLifterType(OTHER_LIFTER_TYPE);
      setCustomType(initial.lifter_type);
    } else {
      setLifterType(initial?.lifter_type || LIFTER_TYPE_OPTIONS[0]);
      setCustomType("");
    }
    setStatus((initial?.status as LifterStatus) ?? "active");
    setNotes(initial?.notes ?? "");
    setZoneIds(initial?.zones?.map((z) => z.id) ?? []);
    setPhotoUrl(initial?.photo_url ? `${API_BASE}${initial.photo_url}?t=${Date.now()}` : "");
    setPhotoErr(null);
    setErr(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, initial]);

  const resolvedType = lifterType === OTHER_LIFTER_TYPE ? customType.trim() : lifterType;

  function toggleZone(id: number) {
    setZoneIds((prev) => (prev.includes(id) ? prev.filter((z) => z !== id) : [...prev, id]));
  }

  async function save() {
    setSaving(true); setErr(null);
    try {
      const method = editing ? "PATCH" : "POST";
      const url = editing ? `${API_BASE}/api/lifters/${initial!.id}` : `${API_BASE}/api/lifters`;
      const res = await fetch(url, {
        method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name:        name.trim(),
          lifter_type: resolvedType,
          status,
          notes:       notes.trim(),
          zone_ids:    zoneIds,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(apiError(data, "Could not save lifter."));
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
      const res = await fetch(`${API_BASE}/api/lifters/${initial.id}/photo`, { method: "POST", body: fd });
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
      const res = await fetch(`${API_BASE}/api/lifters/${initial.id}/photo`, { method: "DELETE" });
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

  function printQrCode() {
    if (!initial) return;
    const url = `${API_BASE}${initial.qrcode_url}`;
    const w = window.open("", "_blank", "width=420,height=520");
    if (!w) return;
    w.document.write(`
      <html>
        <head><title>Lifter ${initial.tag_number}. QR Tag</title></head>
        <body style="margin:0;display:flex;flex-direction:column;align-items:center;justify-content:center;height:100vh;font-family:sans-serif;">
          <img src="${url}" style="width:280px;height:280px;" onload="window.print()" />
          <p style="font-size:20px;font-weight:700;margin-top:12px;">Tag #${initial.tag_number}</p>
          <p style="font-size:13px;color:#666;">${initial.name || "Lifter"}</p>
        </body>
      </html>
    `);
    w.document.close();
  }

  return (
    <Dialog open={open} onOpenChange={(v) => !v && onClose()}>
      <DialogContent className="max-w-md max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{editing ? `Edit Lifter. Tag #${initial!.tag_number}` : "Add Lifter"}</DialogTitle>
          <DialogDescription>
            {editing
              ? "Update this lifter's details and zone clearance."
              : "A tag number and QR code are assigned automatically once saved, print it and attach it to the machine."}
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3">
          {editing && (
            <div className="flex items-center gap-3">
              <div className="w-20 h-20 rounded-md border border-border bg-accent flex items-center justify-center overflow-hidden shrink-0">
                {photoUrl ? (
                  // eslint-disable-next-line @next/next/no-img-element
                  <img src={photoUrl} alt={initial?.name || initial?.tag_number} className="w-full h-full object-cover" />
                ) : (
                  <Forklift size={24} strokeWidth={1.5} className="text-muted" />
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

          {editing && (
            <div className="flex items-center gap-3 rounded-md border border-border bg-accent/40 p-3">
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img src={`${API_BASE}${initial!.qrcode_url}`} alt="QR tag" className="w-16 h-16 rounded bg-white p-1 shrink-0" />
              <div className="min-w-0 flex-1">
                <p className="text-xs font-semibold text-foreground">Tag #{initial!.tag_number}</p>
                <p className="text-[11px] text-muted font-mono truncate">{initial!.qr_payload}</p>
                <Button type="button" variant="outline" size="sm" className="gap-1.5 mt-1.5" onClick={printQrCode}>
                  <Printer size={12} /> Print QR tag
                </Button>
              </div>
            </div>
          )}

          <div>
            <label className="block text-xs font-medium text-muted mb-1.5">Name <span className="font-normal">(optional)</span></label>
            <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Forklift 3 / Warehouse A" />
            <p className="text-xs text-muted mt-1">
              A friendly label for the operator view, the tag number is the real identity and is never editable here.
            </p>
          </div>

          <div>
            <label className="block text-xs font-medium text-muted mb-1.5">Type</label>
            <div className="grid grid-cols-2 gap-1.5">
              {LIFTER_TYPE_OPTIONS.map((t) => (
                <button
                  key={t}
                  type="button"
                  onClick={() => setLifterType(t)}
                  className={`px-2.5 py-1.5 rounded-md border text-xs font-medium transition-colors ${
                    lifterType === t
                      ? "bg-primary text-primary-foreground border-primary"
                      : "bg-card text-foreground border-border hover:bg-accent"
                  }`}
                >
                  {t}
                </button>
              ))}
            </div>
            {lifterType === OTHER_LIFTER_TYPE && (
              <Input
                className="mt-1.5"
                value={customType}
                onChange={(e) => setCustomType(e.target.value)}
                placeholder="Enter type"
              />
            )}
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
                ? "This lifter can be authorized in whichever zones are checked below."
                : "This lifter will be DENIED everywhere, regardless of zone assignment."}
            </p>
          </div>

          <div>
            <label className="block text-xs font-medium text-muted mb-1.5">
              Cleared zones
            </label>
            {zones.length === 0 ? (
              <p className="text-xs text-muted">No zones configured yet, add one in Settings ▸ Zones first.</p>
            ) : (
              <div className="space-y-1 rounded-md border border-border p-2 max-h-40 overflow-y-auto">
                {zones.map((z) => (
                  <label key={z.id} className="flex items-center gap-2 px-1.5 py-1 rounded-md hover:bg-accent cursor-pointer text-sm">
                    <input
                      type="checkbox"
                      checked={zoneIds.includes(z.id)}
                      onChange={() => toggleZone(z.id)}
                      className="rounded border-border"
                    />
                    <MapPin size={12} strokeWidth={1.5} className="text-muted shrink-0" />
                    <span className="truncate">{z.name}</span>
                  </label>
                ))}
              </div>
            )}
            <p className="text-xs text-muted mt-1.5">
              ⚠️ Deny-by-default: a lifter with <strong>no</strong> zone checked is denied at every camera,
              the opposite of an employee with no zone assignment.
            </p>
          </div>

          <div>
            <label className="block text-xs font-medium text-muted mb-1.5">Notes <span className="font-normal">(optional)</span></label>
            <textarea
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              rows={2}
              placeholder="Any additional detail about this lifter"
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
                : <><CheckCircle size={14} /> {editing ? "Save Changes" : "Add Lifter"}</>
              }
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}

/* ── Lifter Card ───────────────────────────────────────────────────────── */

interface CardProps {
  lifter:   LifterRow;
  onEdit:   (l: LifterRow) => void;
  onDelete: (id: number) => void;
  deleting: boolean;
}

function LifterCard({ lifter, onEdit, onDelete, deleting }: CardProps) {
  const [confirmDel, setConfirmDel] = useState(false);
  const active = lifter.status !== "inactive";
  const zoneLess = active && lifter.zones.length === 0;

  return (
    <div className="bg-card rounded-lg border border-border shadow-card overflow-hidden">
      <div className="relative h-32 bg-accent flex items-center justify-center overflow-hidden">
        {lifter.photo_url ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img src={`${API_BASE}${lifter.photo_url}?w=320`} alt={lifter.name || lifter.tag_number} className="w-full h-full object-cover" />
        ) : (
          <Forklift size={28} strokeWidth={1} className="text-muted" />
        )}
        <div className="absolute top-2 right-2">
          <span className={`inline-flex items-center gap-1 text-[10px] px-2 py-0.5 rounded-full font-medium text-white ${
            active ? "bg-success/90" : "bg-destructive/90"
          }`}>
            {formatLifterStatus(lifter.status)}
          </span>
        </div>
        <div className="absolute top-2 left-2">
          <span className="bg-black/60 text-white text-[10px] px-1.5 py-0.5 rounded font-mono">
            #{lifter.tag_number}
          </span>
        </div>
        {zoneLess && (
          <div className="absolute bottom-2 left-2" title="No zone assigned, this lifter is denied at every camera.">
            <span className="inline-flex items-center gap-1 bg-yellow-600/90 text-white text-[10px] px-1.5 py-0.5 rounded">
              <ShieldAlert size={10} strokeWidth={2} /> No zone
            </span>
          </div>
        )}
      </div>

      <div className="p-4">
        <div className="flex items-start justify-between mb-2">
          <div className="min-w-0">
            <p className="text-sm font-semibold text-foreground truncate">{lifter.name || `Lifter ${lifter.tag_number}`}</p>
            <p className="text-xs text-muted truncate">{lifter.lifter_type || "No type listed"}</p>
          </div>
          <div className="flex items-center gap-1 shrink-0 ml-2">
            <button
              onClick={() => onEdit(lifter)}
              className="p-1.5 rounded-md text-muted hover:text-foreground hover:bg-accent transition-colors"
              title="Edit"
            >
              <Pencil size={13} strokeWidth={1.5} />
            </button>
            <button
              onClick={() => {
                if (confirmDel) { onDelete(lifter.id); setConfirmDel(false); }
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

        <div className="flex flex-wrap gap-1 mt-3 pt-3 border-t border-border">
          {lifter.zones.length === 0 ? (
            <span className="text-[11px] text-muted">No zones assigned</span>
          ) : (
            lifter.zones.map((z) => (
              <span key={z.id} className="inline-flex items-center gap-1 text-[10px] px-1.5 py-0.5 rounded-full bg-accent text-foreground">
                <MapPin size={9} strokeWidth={2} /> {z.name}
              </span>
            ))
          )}
        </div>
      </div>
    </div>
  );
}

/* ── Activity tab (lifter zone-authorization event history) ─────────────── */

type LifterDecision = "authorized" | "zone_violation" | "denied" | "unauthorized" | "review_required";

interface LifterEventRow {
  id:              number;
  tag_number:      string;
  name:            string;
  lifter_type:     string;
  decision:        LifterDecision;
  channel:         "qr" | "tag" | "";
  confidence:      number;
  agreement:       number;
  reason:          string;
  tag_image_url:   string;
  scene_image_url: string;
  gate:            string;
  zone_name:       string;
  timestamp:       string;
}

const DECISION_CONFIG: Record<LifterDecision, { label: string; className: string; Icon: React.ElementType }> = {
  authorized:      { label: "Authorized",     className: "bg-success/90 text-white",      Icon: ShieldCheck },
  zone_violation:  { label: "Zone Violation", className: "bg-orange-500/90 text-white",    Icon: ShieldAlert },
  denied:          { label: "Denied",         className: "bg-muted/90 text-white",         Icon: ShieldOff },
  unauthorized:    { label: "Unregistered",   className: "bg-destructive/90 text-white",   Icon: XCircle },
  review_required: { label: "Needs Review",   className: "bg-yellow-500/90 text-white",    Icon: ShieldAlert },
};

const EVENT_PAGE_SIZE = 24;

const EVENT_STATUS_OPTIONS: { value: string; label: string }[] = [
  { value: "",                label: "All" },
  { value: "authorized",      label: "Authorized" },
  { value: "zone_violation",  label: "Zone Violation" },
  { value: "denied",          label: "Denied" },
  { value: "unauthorized",    label: "Unregistered" },
  { value: "review_required", label: "Needs Review" },
];

function LifterActivityTab() {
  const { query: search } = usePageSearch();
  const [events,   setEvents]   = useState<LifterEventRow[]>([]);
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
      const res = await fetch(`${API_BASE}/api/lifters/events?${params.toString()}`);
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
          <p className="text-sm font-semibold text-foreground">No lifter events yet</p>
          <p className="text-xs text-muted mt-1">Events appear here once a camera with Lifter detection enabled reads a QR tag or painted number.</p>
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
                    <img src={`${API_BASE}${ev.scene_image_url}?w=400`} alt={ev.tag_number} className="w-full h-full object-cover" />
                  ) : (
                    <Forklift size={26} strokeWidth={1} className="text-muted" />
                  )}
                  <div className="absolute top-2 right-2">
                    <span className={`inline-flex items-center gap-1 text-[10px] px-2 py-0.5 rounded-full font-medium ${cfg.className}`}>
                      <Icon size={11} strokeWidth={2} /> {cfg.label}
                    </span>
                  </div>
                  <div className="absolute top-2 left-2">
                    <span className="inline-flex items-center gap-1 bg-black/60 text-white text-[10px] px-1.5 py-0.5 rounded">
                      {ev.channel === "qr" ? <QrCode size={10} strokeWidth={2} /> : null}
                      {ev.channel === "qr" ? "QR" : "Tag"}
                    </span>
                  </div>
                </div>
                <div className="p-3">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <p className="text-sm font-semibold text-foreground font-mono truncate">#{ev.tag_number}</p>
                      <p className="text-xs text-muted truncate">{ev.name || "Not registered"}</p>
                    </div>
                    <p className="text-[10px] text-muted whitespace-nowrap shrink-0">{timeAgo(ev.timestamp)}</p>
                  </div>
                  {ev.reason && (
                    <p className="text-[11px] text-muted mt-2 leading-snug">{ev.reason}</p>
                  )}
                  <div className="flex items-center justify-between mt-2 pt-2 border-t border-border text-[10px] text-muted">
                    <span>{ev.gate || "-"}{ev.zone_name ? ` · ${ev.zone_name}` : ""}</span>
                    <span>{Math.round((ev.confidence || 0) * 100)}%</span>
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

export default function LiftersPage() {
  const { query: search } = usePageSearch();
  const [tab,      setTab]      = useState<"registry" | "activity">("registry");
  const [lifters,  setLifters]  = useState<LifterRow[]>([]);
  const [zones,    setZones]    = useState<ZoneRef[]>([]);
  const [loading,  setLoading]  = useState(true);
  const [error,    setError]    = useState<string | null>(null);
  const [formOpen, setFormOpen] = useState(false);
  const [editing,  setEditing]  = useState<LifterRow | null>(null);
  const [deleting, setDeleting] = useState<number | null>(null);

  const load = useCallback(async () => {
    setLoading(true); setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/lifters`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      setLifters(data.lifters ?? []);
    } catch (err) {
      setError(String(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  useEffect(() => {
    fetch(`${API_BASE}/api/zones`)
      .then((r) => r.json())
      .then((d) => setZones(d.zones ?? []))
      .catch(() => setZones([]));
  }, []);

  async function deleteLifter(id: number) {
    setDeleting(id);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/lifters/${id}`, { method: "DELETE" });
      if (!res.ok) {
        const d = await res.json().catch(() => ({}));
        setError(apiError(d, "Could not delete lifter."));
        return;
      }
      await load();
    } catch {
      setError("Network error while deleting lifter.");
    } finally {
      setDeleting(null);
    }
  }

  const filtered = lifters.filter((l) => {
    if (!search) return true;
    const q = search.toLowerCase();
    return (
      l.tag_number.toLowerCase().includes(q)
      || l.name.toLowerCase().includes(q)
      || l.lifter_type.toLowerCase().includes(q)
      || l.zones.some((z) => z.name.toLowerCase().includes(q))
    );
  });

  const activeCount = lifters.filter((l) => l.status !== "inactive").length;
  const inactiveCount = lifters.length - activeCount;

  return (
    <div className="page-shell">
      <div className="page-header">
        <div>
          <h1 className="page-title">Fleet</h1>
          <p className="page-subtitle">
            {tab === "registry" ? (
              loading ? "Loading…" : (
                <>
                  Lifters , {" "}
                  <span className="text-success font-medium">{activeCount} active</span>
                  {inactiveCount > 0 && <> · <span className="text-destructive font-medium">{inactiveCount} inactive</span></>}
                  {" "}· {lifters.length} registered
                </>
              )
            ) : "Zone-authorization decisions made by the lifter detection pipeline (QR + painted-tag OCR)."}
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
              Add Lifter
            </Button>
          </div>
        )}
      </div>

      <FleetKindTabs active="lifters" />

      <div className="flex items-center border border-border rounded-md overflow-hidden w-fit">
        <button
          type="button"
          onClick={() => setTab("registry")}
          className={`inline-flex items-center gap-1.5 px-3.5 py-2 text-xs font-medium transition-colors ${
            tab === "registry" ? "bg-primary text-primary-foreground" : "bg-card text-muted hover:bg-accent"
          }`}
        >
          <Forklift size={13} strokeWidth={1.5} /> Registry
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
        <ListToolbar placeholder="Search lifters by tag number, name, type, or zone…" />
      )}
      {tab === "activity" && (
        <ListToolbar placeholder="Search events by tag number or name…" />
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
          ) : lifters.length === 0 ? (
            <div className="flex flex-col items-center justify-center h-56 text-center bg-card rounded-lg border border-border shadow-card">
              <div className="w-12 h-12 rounded-full bg-accent flex items-center justify-center mb-3">
                <Forklift size={22} strokeWidth={1.5} className="text-muted" />
              </div>
              <p className="text-sm font-semibold text-foreground">No lifters registered</p>
              <p className="text-xs text-muted mt-1">Click &quot;Add Lifter&quot; to register your first forklift or lifter.</p>
            </div>
          ) : filtered.length === 0 ? (
            <div className="bg-card rounded-lg border border-border shadow-card p-8 text-center">
              <p className="text-sm text-muted">No lifters match &ldquo;{search}&rdquo;.</p>
            </div>
          ) : (
            <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4">
              {filtered.map((l) => (
                <LifterCard
                  key={l.id}
                  lifter={l}
                  onEdit={(row) => { setEditing(row); setFormOpen(true); }}
                  onDelete={deleteLifter}
                  deleting={deleting === l.id}
                />
              ))}
            </div>
          )}
        </>
      ) : (
        <LifterActivityTab />
      )}

      <LifterFormDialog
        open={formOpen}
        onClose={() => setFormOpen(false)}
        onSaved={load}
        initial={editing}
        zones={zones}
      />
    </div>
  );
}
