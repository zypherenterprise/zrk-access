"use client";

import { useState, useCallback, useEffect, useRef } from "react";
import { useRouter } from "next/navigation";
import {
  CheckCircle, XCircle, RefreshCw, Users, MapPin, Video, UserPlus,
  Download, Upload, HardDriveDownload, Undo2, Fingerprint, ScanFace,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import EmployeeGalleryDialog from "@/components/EmployeeGalleryDialog";
import { API_BASE as API } from "@/lib/api";
import { usePageSearch } from "@/lib/page-search";
import { FiltersCard } from "@/components/filters/FiltersCard";
import { ListToolbar } from "@/components/filters/ListToolbar";
import { FilterSelect } from "@/components/filters/FilterSelect";
import { DataTablePagination } from "@/components/shared/DataTablePagination";
import { TableActionsDropdown } from "@/components/shared/TableActionsDropdown";
import { ZrkLoader } from "@/components/ui/zrk-loader";
import { useResponsiveAction } from "@/hooks/useResponsiveAction";
import { cn } from "@/lib/utils";
import { PersonEditDialog } from "@/components/PersonEditDialog";

interface Zone { id: number; name: string; description: string; }
interface EnrolledFace {
  id?:         number | null;
  name:        string;
  images:      number;
  preview:     string | null;
  zones:       Zone[];
  designation: string;
  employee_code?: string;
  has_device_pin?: boolean;
  hrm_status?: string;
  fingerprint_enrolled?: boolean;
  zk_face_enrolled?: boolean;
  camera_enrolled?: boolean;
}


export default function EmployeesPage() {
  const router = useRouter();
  const { open } = useResponsiveAction();
  const { query: search } = usePageSearch();
  const [faces, setFaces] = useState<EnrolledFace[]>([]);
  const [loading, setLoading] = useState(true);
  const [galleryName, setGalleryName] = useState<string | null>(null);
  const [editTarget, setEditTarget] = useState<EnrolledFace | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const [backupBusy, setBackupBusy] = useState<"export" | "full" | "restore" | "prev" | null>(null);
  const [backupMsg, setBackupMsg] = useState<{ type: "success" | "error"; text: string } | null>(null);
  const [statusFilter, setStatusFilter] = useState("");
  const [kindFilter, setKindFilter] = useState("");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(25);
  const backupInputRef = useRef<HTMLInputElement>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const r = await fetch(`${API}/api/faces`);
      if (!r.ok) return;
      const d = await r.json();
      setFaces(d.faces ?? []);
    } catch {} finally { setLoading(false); }
  }, []);

  useEffect(() => { load(); }, [load]);
  useEffect(() => { setPage(1); }, [search, statusFilter, kindFilter, pageSize]);

  const flashBackupMsg = (type: "success" | "error", text: string) => {
    setBackupMsg({ type, text });
    setTimeout(() => setBackupMsg(null), 5000);
  };

  const downloadBlob = async (url: string, fallbackName: string) => {
    const r = await fetch(url);
    if (!r.ok) {
      const err = await r.json().catch(() => ({}));
      throw new Error(err.detail || `Download failed (${r.status})`);
    }
    const blob = await r.blob();
    const cd = r.headers.get("Content-Disposition") || "";
    const match = /filename="?([^"]+)"?/i.exec(cd);
    const filename = match?.[1] || fallbackName;
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(a.href);
  };

  const exportRoster = async () => {
    setBackupBusy("export");
    try {
      await downloadBlob(`${API}/api/faces/export`, "employees_roster.zip");
      flashBackupMsg("success", "Employee roster downloaded (centre photos + data).");
    } catch (e) {
      flashBackupMsg("error", e instanceof Error ? e.message : "Export failed.");
    } finally {
      setBackupBusy(null);
    }
  };

  const downloadFullBackup = async () => {
    setBackupBusy("full");
    try {
      await downloadBlob(`${API}/api/faces/backup`, "enrollments_backup.zip");
      flashBackupMsg("success", "Full enrollment backup downloaded.");
    } catch (e) {
      flashBackupMsg("error", e instanceof Error ? e.message : "Backup download failed.");
    } finally {
      setBackupBusy(null);
    }
  };

  const restoreBackup = async (file: File) => {
    if (!confirm(
      "Restore will REPLACE all current enrollments with the backup file. Continue?"
    )) return;
    setBackupBusy("restore");
    try {
      const body = new FormData();
      body.append("file", file);
      const r = await fetch(`${API}/api/faces/backup/restore`, { method: "POST", body });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || "Restore failed.");
      await load();
      flashBackupMsg("success", d.message || "Backup restored.");
    } catch (e) {
      flashBackupMsg("error", e instanceof Error ? e.message : "Restore failed.");
    } finally {
      setBackupBusy(null);
      if (backupInputRef.current) backupInputRef.current.value = "";
    }
  };

  const restorePrevious = async () => {
    if (!confirm(
      "Restore the PREVIOUS server backup?\n\n" +
      "Use this after an accidental delete, it restores the snapshot from before the last auto-update.\n" +
      "This replaces all current enrollments."
    )) return;
    setBackupBusy("prev");
    try {
      const r = await fetch(`${API}/api/faces/backup/restore-previous`, { method: "POST" });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || "Restore previous failed.");
      await load();
      flashBackupMsg("success", d.message || "Previous backup restored.");
    } catch (e) {
      flashBackupMsg("error", e instanceof Error ? e.message : "Restore previous failed.");
    } finally {
      setBackupBusy(null);
    }
  };

  const deleteFace = async (name: string) => {
    if (!confirm(`Remove enrollment for "${name.replace(/_/g, " ")}"? This cannot be undone.`)) return;
    setDeleting(name);
    try {
      await fetch(`${API}/api/faces/${encodeURIComponent(name)}`, { method: "DELETE" });
      await load();
    } catch {} finally { setDeleting(null); }
  };

  const filtered = faces.filter((f) => {
    if (statusFilter === "ACTIVE" && f.hrm_status === "INACTIVE") return false;
    if (statusFilter === "INACTIVE" && f.hrm_status !== "INACTIVE") return false;
    if (kindFilter === "camera" && f.camera_enrolled === false) return false;
    if (kindFilter === "reader" && f.camera_enrolled !== false) return false;
    if (kindFilter === "no-fp" && f.fingerprint_enrolled) return false;
    if (kindFilter === "no-zk" && f.zk_face_enrolled) return false;
    if (!search) return true;
    const q = search.toLowerCase();
    return (
      f.name.toLowerCase().includes(q)
      || f.name.replace(/_/g, " ").toLowerCase().includes(q)
      || (f.employee_code || "").toLowerCase().includes(q)
    );
  });
  const pageCount = Math.max(1, Math.ceil(filtered.length / pageSize) || 1);
  const safePage = Math.min(page, pageCount);
  const pageRows = filtered.slice((safePage - 1) * pageSize, safePage * pageSize);

  return (
    <div className="page-shell">
      <div className="page-header">
        <div>
          <h1 className="page-title">People</h1>
          <p className="page-subtitle">
            <span className="text-success font-medium">{faces.length}</span> people
            {" · "}camera faces and SpeedFace-only staff. Edit a person to enroll on the reader.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <input
            ref={backupInputRef}
            type="file"
            accept=".zip,application/zip"
            className="hidden"
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) void restoreBackup(f);
            }}
          />
          <Button
            variant="outline"
            size="sm"
            onClick={exportRoster}
            disabled={backupBusy !== null}
            className="gap-1.5"
            title="Download all employees with centre photo and data"
          >
            <Download size={13} strokeWidth={1.5} />
            {backupBusy === "export" ? "Exporting…" : "Export"}
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={downloadFullBackup}
            disabled={backupBusy !== null}
            className="gap-1.5"
            title="Download full backup (embeddings + faces + zones)"
          >
            <HardDriveDownload size={13} strokeWidth={1.5} />
            {backupBusy === "full" ? "…" : "Backup"}
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={() => backupInputRef.current?.click()}
            disabled={backupBusy !== null}
            className="gap-1.5"
            title="Upload a backup ZIP to restore all enrollments"
          >
            <Upload size={13} strokeWidth={1.5} />
            {backupBusy === "restore" ? "Restoring…" : "Restore"}
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={restorePrevious}
            disabled={backupBusy !== null}
            className="gap-1.5"
            title="Undo accidental delete, restore the previous auto-backup on the server"
          >
            <Undo2 size={13} strokeWidth={1.5} />
            {backupBusy === "prev" ? "Restoring…" : "Undo delete"}
          </Button>
          <Button variant="outline" size="sm" onClick={load} className="gap-1.5">
            <RefreshCw size={13} strokeWidth={1.5} />
            Refresh
          </Button>
          <Button size="sm" onClick={() => router.push("/employees/enroll")} className="gap-1.5">
            <Video size={14} strokeWidth={1.5} />
            Enroll camera face
          </Button>
        </div>
      </div>

      {backupMsg && (
        <div className={`flex items-center gap-2 px-3 py-2 rounded-md text-sm border ${
          backupMsg.type === "success"
            ? "bg-success/10 border-success/20 text-success"
            : "bg-destructive/10 border-destructive/20 text-destructive"
        }`}>
          {backupMsg.type === "success" ? <CheckCircle size={14} /> : <XCircle size={14} />}
          {backupMsg.text}
        </div>
      )}

      <FiltersCard>
        <div className="flex flex-col gap-3 lg:flex-row lg:items-end">
          <FilterSelect
            label="Status"
            value={statusFilter}
            onChange={setStatusFilter}
            options={[
              { value: "", label: "All" },
              { value: "ACTIVE", label: "Active" },
              { value: "INACTIVE", label: "Inactive" },
            ]}
          />
          <FilterSelect
            label="Record"
            value={kindFilter}
            onChange={setKindFilter}
            options={[
              { value: "", label: "Everyone" },
              { value: "camera", label: "Has camera photo" },
              { value: "reader", label: "SpeedFace only" },
              { value: "no-fp", label: "No fingerprint" },
              { value: "no-zk", label: "No reader face" },
            ]}
          />
        </div>
      </FiltersCard>

      <ListToolbar
        placeholder="Search people by name or ID…"
        pageSize={pageSize >= 10000 ? "all" : String(pageSize)}
        pageSizeId="people-page-size"
        onPageSizeChange={(v) => setPageSize(v === "all" ? 10000 : Number(v) || 25)}
      />

      {loading ? (
        <div className="flex h-56 items-center justify-center bg-card rounded-lg border border-border shadow-card">
          <ZrkLoader size={36} />
        </div>
      ) : filtered.length === 0 ? (
        <div className="flex flex-col items-center justify-center h-56 text-center bg-card rounded-lg border border-border shadow-card">
          <div className="w-12 h-12 rounded-full bg-accent flex items-center justify-center mb-3">
            <Users size={22} strokeWidth={1.5} className="text-muted" />
          </div>
          {search ? (
            <>
              <p className="text-sm font-medium text-foreground">No results for &ldquo;{search}&rdquo;</p>
              <p className="text-xs text-muted mt-1">Try a different search term.</p>
            </>
          ) : (
            <>
              <p className="text-sm font-medium text-foreground">No people enrolled yet</p>
              <p className="text-xs text-muted mt-1 mb-4">
                Use guided webcam enrolment for camera faces. Enroll fingerprint and ZK face on the SpeedFace reader.
              </p>
              <Button size="sm" onClick={() => router.push("/employees/enroll")} className="gap-1.5">
                <UserPlus size={14} strokeWidth={1.5} />
                Enroll First Person
              </Button>
            </>
          )}
        </div>
      ) : (
        <div className="bg-card rounded-lg border border-border shadow-card overflow-hidden">
          <div className="table-scroll">
            <table className="w-full text-sm min-w-[640px]">
              <thead>
                <tr className="bg-accent/70 border-b border-border">
                  <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">ID</th>
                  <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Person</th>
                  <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">ID</th>
                  <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Role</th>
                  <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Zone Access</th>
                  <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">ZK</th>
                  <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Status</th>
                  <th className="h-10 px-4 text-right text-xs font-semibold text-muted uppercase tracking-wide">Actions</th>
                </tr>
              </thead>
              <tbody>
                {pageRows.map((face) => {
                  const displayName = face.name.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
                  const initials = displayName.split(" ").map((w) => w[0] ?? "").slice(0, 2).join("").toUpperCase();
                  const onReaderOnly = face.camera_enrolled === false;
                  return (
                    <tr key={face.name} onClick={() => open(
                      onReaderOnly
                        ? `/employees/${encodeURIComponent(face.name)}/edit`
                        : `/employees/${encodeURIComponent(face.name)}`,
                      () => onReaderOnly ? setEditTarget(face) : setGalleryName(face.name),
                    )}
                      className="border-b border-border last:border-0 hover:bg-accent transition-colors cursor-pointer">
                      <td className="px-4 py-3 font-mono text-xs text-muted">{face.id ?? "-"}</td>
                      <td className="px-4 py-3">
                        <div className="flex items-center gap-3">
                          <div className="w-9 h-9 rounded-full overflow-hidden border border-border shrink-0">
                            {face.preview ? (
                              /* eslint-disable-next-line @next/next/no-img-element */
                              <img src={face.preview} alt={displayName} className="w-full h-full object-cover" />
                            ) : (
                              <div className="w-full h-full flex items-center justify-center text-xs font-semibold bg-primary-light text-primary">
                                {initials}
                              </div>
                            )}
                          </div>
                          <div>
                            <p className="font-medium text-foreground leading-tight">{displayName}</p>
                            <p className="text-[10px] text-muted">
                              {onReaderOnly
                                ? "On SpeedFace · no camera photo"
                                : `${face.images} pose${face.images !== 1 ? "s" : ""} captured`}
                            </p>
                          </div>
                        </div>
                      </td>
                      <td className="px-4 py-3">
                        <p className="font-mono text-xs text-foreground">{face.employee_code || "-"}</p>
                      </td>
                      <td className="px-4 py-3">
                        {face.designation ? (
                          <span className="inline-flex items-center px-1.5 py-0.5 rounded bg-accent text-foreground text-[11px] font-medium">
                            {face.designation}
                          </span>
                        ) : (
                          <span className="text-xs text-muted italic">, </span>
                        )}
                      </td>
                      <td className="px-4 py-3">
                        {face.zones?.length ? (
                          <div className="flex flex-wrap gap-1">
                            {face.zones.slice(0, 3).map((z) => (
                              <span key={z.id} className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-primary/10 text-primary text-[10px] font-medium">
                                <MapPin size={9} />{z.name}
                              </span>
                            ))}
                          </div>
                        ) : (
                          <span className="text-xs text-muted italic">Camera: all · ZK: none</span>
                        )}
                      </td>
                      <td className="px-4 py-3">
                        <div className="flex items-center gap-1.5">
                          <span
                            title={face.fingerprint_enrolled
                              ? "Fingerprint harvested from a SpeedFace reader"
                              : "Enroll fingerprint on the SpeedFace reader"}
                            className={cn(
                              "inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-medium",
                              face.fingerprint_enrolled
                                ? "bg-success/15 text-success"
                                : "bg-amber-500/15 text-amber-700 dark:text-amber-400",
                            )}
                          >
                            <Fingerprint size={12} />
                            {face.fingerprint_enrolled ? "FP" : "No FP"}
                          </span>
                          <span
                            title={face.zk_face_enrolled
                              ? "ZK face harvested from a reader"
                              : "Enroll face on the SpeedFace reader"}
                            className={cn(
                              "inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-medium",
                              face.zk_face_enrolled
                                ? "bg-success/15 text-success"
                                : "bg-amber-500/15 text-amber-700 dark:text-amber-400",
                            )}
                          >
                            <ScanFace size={12} />
                            {face.zk_face_enrolled ? "Face" : "No face"}
                          </span>
                        </div>
                      </td>
                      <td className="px-4 py-3">
                        <span className={`inline-flex items-center px-1.5 py-0.5 rounded text-[11px] font-medium ${
                          face.hrm_status === "INACTIVE"
                            ? "bg-accent text-muted"
                            : "bg-success/10 text-success"
                        }`}>
                          {face.hrm_status === "INACTIVE" ? "Inactive" : "Active"}
                        </span>
                      </td>
                      <td className="px-4 py-3 text-right">
                        <TableActionsDropdown
                          onEdit={() => open(`/employees/${encodeURIComponent(face.name)}/edit`, () => setEditTarget(face))}
                          onGallery={onReaderOnly ? undefined : () => open(`/employees/${encodeURIComponent(face.name)}`, () => setGalleryName(face.name))}
                          onDelete={onReaderOnly ? undefined : () => deleteFace(face.name)}
                          deleteDisabled={deleting === face.name}
                        />
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <DataTablePagination
            currentPage={safePage}
            totalItems={filtered.length}
            pageSize={pageSize}
            onPageChange={setPage}
          />
        </div>
      )}

      {galleryName && (
        <EmployeeGalleryDialog open={galleryName !== null} name={galleryName}
          onClose={() => setGalleryName(null)} onChanged={load} />
      )}
      {editTarget && (
        <PersonEditDialog open={editTarget !== null} employeeName={editTarget.name}
          currentZones={editTarget.zones} currentDesignation={editTarget.designation}
          currentCode={editTarget.employee_code || ""} hasDevicePin={Boolean(editTarget.has_device_pin)}
          currentStatus={editTarget.hrm_status || "ACTIVE"}
          fingerprintEnrolled={Boolean(editTarget.fingerprint_enrolled)}
          zkFaceEnrolled={Boolean(editTarget.zk_face_enrolled)}
          onClose={() => setEditTarget(null)} onSaved={load} />
      )}
    </div>
  );
}
