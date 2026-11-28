"use client";

import { useEffect, useState } from "react";
import { API_BASE } from "@/lib/api";
import { apiFetch } from "@/lib/live-fetch";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";

export interface RoleOption { id: number; name: string }

export interface ConsoleUser {
  id: number;
  name: string;
  email: string;
  status: string;
  role_id: number | null;
  created_at?: string | null;
  last_login_at?: string | null;
  primary?: boolean;
  builtin?: boolean;
}

interface Props {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  user: ConsoleUser | null;
  roles: RoleOption[];
  onSaved: () => void;
}

export function UserFormModal({ open, onOpenChange, user, roles, onSaved }: Props) {
  const editing = user != null;
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [roleId, setRoleId] = useState("");
  const [status, setStatus] = useState("approved");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!open) return;
    setError("");
    setPassword("");
    setName(user?.name ?? "");
    setEmail(user?.email ?? "");
    setRoleId(user?.role_id != null ? String(user.role_id) : "");
    setStatus(user?.status ?? "approved");
  }, [open, user]);

  async function save(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    setError("");
    try {
      const res = editing
        ? await apiFetch(`${API_BASE}/api/users/${user.id}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              name,
              role_id: roleId ? Number(roleId) : null,
              status,
            }),
          })
        : await apiFetch(`${API_BASE}/api/users`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              name,
              email,
              password,
              role_id: roleId ? Number(roleId) : null,
            }),
          });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        setError(typeof data.detail === "string" ? data.detail : "Could not save that user.");
        return;
      }
      onOpenChange(false);
      onSaved();
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>{editing ? "Edit user" : "Add user"}</DialogTitle>
          <DialogDescription>
            {editing
              ? "Change the name, role, or account status."
              : "Create an approved console account. Access comes from the role."}
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={save} className="space-y-4">
          {error && (
            <p className="rounded-md bg-destructive/10 px-3 py-2 text-sm text-destructive">{error}</p>
          )}
          <div className="space-y-1.5">
            <label className="text-sm font-medium" htmlFor="user-name">Name</label>
            <Input id="user-name" value={name} onChange={(e) => setName(e.target.value)} required />
          </div>
          <div className="space-y-1.5">
            <label className="text-sm font-medium" htmlFor="user-email">Email</label>
            <Input
              id="user-email"
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              required
              disabled={editing}
            />
          </div>
          {!editing && (
            <div className="space-y-1.5">
              <label className="text-sm font-medium" htmlFor="user-password">Password</label>
              <Input
                id="user-password"
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
                minLength={8}
              />
            </div>
          )}
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="space-y-1.5">
              <label className="text-sm font-medium" htmlFor="user-role">Role</label>
              <select
                id="user-role"
                className="h-9 w-full rounded-md border border-border bg-card px-3 text-sm"
                value={roleId}
                onChange={(e) => setRoleId(e.target.value)}
              >
                <option value="">No role</option>
                {roles.map((role) => (
                  <option key={role.id} value={role.id}>{role.name}</option>
                ))}
              </select>
            </div>
            {editing && (
              <div className="space-y-1.5">
                <label className="text-sm font-medium" htmlFor="user-status">Status</label>
                <select
                  id="user-status"
                  className="h-9 w-full rounded-md border border-border bg-card px-3 text-sm"
                  value={status}
                  onChange={(e) => setStatus(e.target.value)}
                >
                  <option value="pending">Pending</option>
                  <option value="approved">Active</option>
                  <option value="suspended">Inactive</option>
                  <option value="rejected">Rejected</option>
                </select>
              </div>
            )}
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>Cancel</Button>
            <Button type="submit" disabled={saving}>{saving ? "Saving…" : editing ? "Save" : "Create user"}</Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
