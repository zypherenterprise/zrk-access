"use client";

import { useEffect, useState } from "react";
import { KeyRound, Pencil, Plus, Shield, Trash2, Users } from "lucide-react";
import { API_BASE } from "@/lib/api";
import { apiFetch } from "@/lib/live-fetch";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import {
  Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import {
  RoleEditModal, type Permission, type RoleRow,
} from "@/components/roles/RoleEditModal";

export default function RolesPage() {
  const [catalog, setCatalog] = useState<Permission[]>([]);
  const [roles, setRoles] = useState<RoleRow[]>([]);
  const [error, setError] = useState("");
  const [createOpen, setCreateOpen] = useState(false);
  const [editing, setEditing] = useState<RoleRow | null>(null);
  const [deleting, setDeleting] = useState<RoleRow | null>(null);
  const [busy, setBusy] = useState(false);

  async function load() {
    const [c, r] = await Promise.all([
      apiFetch(`${API_BASE}/api/roles/permissions`).then((res) => res.json()),
      apiFetch(`${API_BASE}/api/roles`).then((res) => res.json()),
    ]);
    setCatalog(c.permissions ?? []);
    setRoles(r.roles ?? []);
  }

  useEffect(() => { load().catch(() => setError("Could not load roles.")); }, []);

  const assigned = roles.reduce((sum, role) => sum + role.permissions.length, 0);
  const people = roles.reduce((sum, role) => sum + (role.user_count ?? 0), 0);

  async function confirmDelete() {
    if (!deleting) return;
    setBusy(true);
    setError("");
    try {
      const res = await apiFetch(`${API_BASE}/api/roles/${deleting.id}`, { method: "DELETE" });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        setError(typeof data.detail === "string" ? data.detail : "Could not delete that role.");
        return;
      }
      setDeleting(null);
      await load();
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-foreground">Roles & permissions</h1>
          <p className="text-sm text-muted mt-1">Manage roles and assign permissions.</p>
        </div>
        <Button onClick={() => setCreateOpen(true)}>
          <Plus className="mr-2 h-4 w-4" />
          New role
        </Button>
      </div>
      {error && <p className="text-sm text-destructive">{error}</p>}

      <div className="grid gap-4 sm:grid-cols-3">
        <Card>
          <CardContent className="flex items-center gap-3 pt-5">
            <div className="flex h-10 w-10 items-center justify-center rounded-lg bg-primary/10 text-primary">
              <Shield className="h-5 w-5" />
            </div>
            <div>
              <p className="text-2xl font-semibold">{roles.length}</p>
              <p className="text-xs text-muted">Total roles</p>
            </div>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="flex items-center gap-3 pt-5">
            <div className="flex h-10 w-10 items-center justify-center rounded-lg bg-primary/10 text-primary">
              <KeyRound className="h-5 w-5" />
            </div>
            <div>
              <p className="text-2xl font-semibold">{assigned}</p>
              <p className="text-xs text-muted">Permissions assigned</p>
            </div>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="flex items-center gap-3 pt-5">
            <div className="flex h-10 w-10 items-center justify-center rounded-lg bg-success/10 text-success">
              <Users className="h-5 w-5" />
            </div>
            <div>
              <p className="text-2xl font-semibold">{people}</p>
              <p className="text-xs text-muted">Users across roles</p>
            </div>
          </CardContent>
        </Card>
      </div>

      <Card className="overflow-hidden">
        <CardHeader>
          <h2 className="text-lg font-semibold">All roles</h2>
          <p className="text-sm text-muted">Edit a role to change its description or permissions.</p>
        </CardHeader>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[640px] text-sm">
            <thead className="border-t border-border text-left text-muted">
              <tr>
                <th className="px-5 py-3 font-medium">Role name</th>
                <th className="px-5 py-3 font-medium">Description</th>
                <th className="px-5 py-3 font-medium">Permissions</th>
                <th className="px-5 py-3 font-medium">Users</th>
                <th className="px-5 py-3 text-right font-medium">Actions</th>
              </tr>
            </thead>
            <tbody>
              {roles.length === 0 ? (
                <tr>
                  <td colSpan={5} className="px-5 py-16 text-center text-muted">
                    <Shield className="mx-auto mb-2 h-10 w-10 opacity-40" />
                    No roles yet
                  </td>
                </tr>
              ) : roles.map((role) => (
                <tr key={role.id} className="border-t border-border">
                  <td className="px-5 py-3 font-medium">{role.name}</td>
                  <td className="max-w-[240px] truncate px-5 py-3 text-muted">{role.description || "—"}</td>
                  <td className="px-5 py-3">
                    <Badge variant="outline">{role.permissions.length} permissions</Badge>
                  </td>
                  <td className="px-5 py-3">{role.user_count ?? 0}</td>
                  <td className="px-5 py-3 text-right">
                    <div className="flex justify-end gap-1">
                      {role.builtin ? (
                        <span className="px-2 text-xs text-muted">Built in</span>
                      ) : (
                        <>
                      <Button size="sm" variant="ghost" onClick={() => setEditing(role)}>
                        <Pencil className="h-3.5 w-3.5" />
                        Edit
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        className="text-destructive"
                        disabled={(role.user_count ?? 0) > 0}
                        title={(role.user_count ?? 0) > 0 ? "Reassign users before deleting this role" : "Delete role"}
                        onClick={() => setDeleting(role)}
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                        Delete
                      </Button>
                        </>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      <RoleEditModal
        open={createOpen}
        onOpenChange={setCreateOpen}
        role={null}
        catalog={catalog}
        onSaved={() => { load().catch(() => setError("Could not load roles.")); }}
      />
      <RoleEditModal
        open={editing != null}
        onOpenChange={(open) => !open && setEditing(null)}
        role={editing}
        catalog={catalog}
        onSaved={() => { load().catch(() => setError("Could not load roles.")); }}
      />

      <Dialog open={deleting != null} onOpenChange={(open) => !open && setDeleting(null)}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>Delete role “{deleting?.name}”?</DialogTitle>
            <DialogDescription>
              This cannot be undone. Users still assigned to the role must be moved first.
            </DialogDescription>
          </DialogHeader>
          <div className="flex justify-end gap-2">
            <Button variant="outline" onClick={() => setDeleting(null)} disabled={busy}>Cancel</Button>
            <Button variant="destructive" onClick={confirmDelete} disabled={busy}>
              {busy ? "Deleting…" : "Delete"}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
