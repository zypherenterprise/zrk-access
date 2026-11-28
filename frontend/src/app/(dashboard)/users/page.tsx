"use client";

import { useEffect, useMemo, useState } from "react";
import { Pencil, Plus, Trash2 } from "lucide-react";
import { API_BASE } from "@/lib/api";
import { apiFetch } from "@/lib/live-fetch";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import {
  Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import {
  UserFormModal, type ConsoleUser, type RoleOption,
} from "@/components/users/UserFormModal";

const STATUS_LABEL: Record<string, string> = {
  pending: "Pending",
  approved: "Active",
  suspended: "Inactive",
  rejected: "Rejected",
};

function statusVariant(status: string): "success" | "warning" | "destructive" | "muted" {
  if (status === "approved") return "success";
  if (status === "pending") return "warning";
  if (status === "rejected") return "destructive";
  return "muted";
}

export default function UsersPage() {
  const [users, setUsers] = useState<ConsoleUser[]>([]);
  const [roles, setRoles] = useState<RoleOption[]>([]);
  const [query, setQuery] = useState("");
  const [error, setError] = useState("");
  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<ConsoleUser | null>(null);
  const [viewing, setViewing] = useState<ConsoleUser | null>(null);
  const [deleting, setDeleting] = useState<ConsoleUser | null>(null);
  const [busy, setBusy] = useState(false);

  const roleName = useMemo(() => {
    const map = new Map(roles.map((role) => [role.id, role.name]));
    return (id: number | null) => (id == null ? "No role" : map.get(id) ?? "No role");
  }, [roles]);

  async function load() {
    const [u, r] = await Promise.all([
      apiFetch(`${API_BASE}/api/users`).then((res) => res.json()),
      apiFetch(`${API_BASE}/api/roles`).then((res) => res.json()),
    ]);
    setUsers(u.users ?? []);
    setRoles(r.roles ?? []);
  }

  useEffect(() => { load().catch(() => setError("Could not load users.")); }, []);

  const shown = users.filter((user) => {
    const q = query.trim().toLowerCase();
    if (!q) return true;
    return user.name.toLowerCase().includes(q)
      || user.email.toLowerCase().includes(q)
      || roleName(user.role_id).toLowerCase().includes(q);
  });

  function openCreate() {
    setEditing(null);
    setFormOpen(true);
  }

  function openEdit(user: ConsoleUser) {
    setViewing(null);
    setEditing(user);
    setFormOpen(true);
  }

  async function setStatus(user: ConsoleUser, status: string) {
    setBusy(true);
    try {
      await apiFetch(`${API_BASE}/api/users/${user.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status }),
      });
      await load();
    } finally {
      setBusy(false);
    }
  }

  async function confirmDelete() {
    if (!deleting) return;
    setBusy(true);
    try {
      const res = await apiFetch(`${API_BASE}/api/users/${deleting.id}`, { method: "DELETE" });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        setError(typeof data.detail === "string" ? data.detail : "Could not delete that user.");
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
          <h1 className="text-2xl font-bold text-foreground">Users</h1>
          <p className="text-sm text-muted mt-1">Manage console accounts and the role each one holds.</p>
        </div>
        <Button onClick={openCreate}>
          <Plus className="mr-2 h-4 w-4" />
          Add user
        </Button>
      </div>

      <Input
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder="Search users…"
        className="max-w-md"
      />
      {error && <p className="text-sm text-destructive">{error}</p>}

      <div className="overflow-hidden rounded-lg border border-border">
        <div className="overflow-x-auto">
          <table className="w-full min-w-[760px] text-sm">
            <thead className="bg-accent/40 text-left text-muted">
              <tr>
                <th className="px-4 py-3 font-medium">Name</th>
                <th className="px-4 py-3 font-medium">Email</th>
                <th className="px-4 py-3 font-medium">Role</th>
                <th className="px-4 py-3 font-medium">Status</th>
                <th className="px-4 py-3 text-right font-medium">Actions</th>
              </tr>
            </thead>
            <tbody>
              {shown.length === 0 ? (
                <tr>
                  <td colSpan={5} className="px-4 py-12 text-center text-muted">No users found</td>
                </tr>
              ) : shown.map((user) => (
                <tr
                  key={user.id}
                  className="cursor-pointer border-t border-border hover:bg-accent/30"
                  onClick={() => setViewing(user)}
                >
                  <td className="px-4 py-3 font-medium">{user.name || user.email}</td>
                  <td className="px-4 py-3">{user.email}</td>
                  <td className="px-4 py-3">{roleName(user.role_id)}</td>
                  <td className="px-4 py-3" onClick={(e) => e.stopPropagation()}>
                    {user.primary ? (
                      <Badge variant="success">Active</Badge>
                    ) : user.status === "approved" || user.status === "suspended" ? (
                      <div className="flex items-center gap-2">
                        <Switch
                          checked={user.status === "approved"}
                          disabled={busy}
                          onCheckedChange={(on) => setStatus(user, on ? "approved" : "suspended")}
                        />
                        <span className="text-muted">{user.status === "approved" ? "Active" : "Inactive"}</span>
                      </div>
                    ) : (
                      <Badge variant={statusVariant(user.status)}>{STATUS_LABEL[user.status] ?? user.status}</Badge>
                    )}
                  </td>
                  <td className="px-4 py-3 text-right" onClick={(e) => e.stopPropagation()}>
                    <div className="flex justify-end gap-1">
                      {user.status === "pending" && (
                        <>
                          <Button size="sm" variant="ghost" disabled={busy} onClick={() => setStatus(user, "approved")}>Approve</Button>
                          <Button size="sm" variant="ghost" disabled={busy} onClick={() => setStatus(user, "rejected")}>Reject</Button>
                        </>
                      )}
                      {!user.primary && (
                        <>
                      <Button size="sm" variant="ghost" onClick={() => openEdit(user)}>
                        <Pencil className="h-3.5 w-3.5" />
                        Edit
                      </Button>
                      <Button size="sm" variant="ghost" className="text-destructive" onClick={() => setDeleting(user)}>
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
      </div>

      <UserFormModal
        open={formOpen}
        onOpenChange={setFormOpen}
        user={editing}
        roles={roles}
        onSaved={() => { load().catch(() => setError("Could not load users.")); }}
      />

      <Dialog open={viewing != null} onOpenChange={(open) => !open && setViewing(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>User details</DialogTitle>
            <DialogDescription>Account information for this console user.</DialogDescription>
          </DialogHeader>
          {viewing && (
            <dl className="grid grid-cols-2 gap-4 text-sm">
              <div>
                <dt className="text-muted">Name</dt>
                <dd className="font-medium">{viewing.name || "—"}</dd>
              </div>
              <div>
                <dt className="text-muted">Status</dt>
                <dd><Badge variant={statusVariant(viewing.status)}>{STATUS_LABEL[viewing.status] ?? viewing.status}</Badge></dd>
              </div>
              <div className="col-span-2">
                <dt className="text-muted">Email</dt>
                <dd>{viewing.email}</dd>
              </div>
              <div>
                <dt className="text-muted">Role</dt>
                <dd>{roleName(viewing.role_id)}</dd>
              </div>
              <div>
                <dt className="text-muted">Last login</dt>
                <dd>{viewing.last_login_at || "—"}</dd>
              </div>
            </dl>
          )}
          <div className="flex justify-end gap-2">
            <Button variant="outline" onClick={() => setViewing(null)}>Close</Button>
            {viewing && !viewing.primary && <Button onClick={() => openEdit(viewing)}>Edit user</Button>}
          </div>
        </DialogContent>
      </Dialog>

      <Dialog open={deleting != null} onOpenChange={(open) => !open && setDeleting(null)}>
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>Delete user</DialogTitle>
            <DialogDescription>This removes the console account. It cannot be undone.</DialogDescription>
          </DialogHeader>
          {deleting && (
            <div className="rounded-lg border border-border p-4 text-sm">
              <p className="font-medium">{deleting.name || deleting.email}</p>
              <p className="text-muted">{deleting.email}</p>
            </div>
          )}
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
