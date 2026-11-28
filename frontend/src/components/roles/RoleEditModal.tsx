"use client";

import { useEffect, useState } from "react";
import { KeyRound } from "lucide-react";
import { API_BASE } from "@/lib/api";
import { apiFetch } from "@/lib/live-fetch";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import {
  Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";

export interface Permission { id: string; module: string; name: string }
export interface RoleRow {
  id: number;
  name: string;
  description: string;
  permissions: string[];
  user_count?: number;
  builtin?: boolean;
}

interface Props {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  role: RoleRow | null;
  catalog: Permission[];
  onSaved: () => void;
}

export function RoleEditModal({ open, onOpenChange, role, catalog, onSaved }: Props) {
  const creating = role == null;
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!open) return;
    setError("");
    setName(role?.name ?? "");
    setDescription(role?.description ?? "");
    setSelected(role?.permissions ?? []);
  }, [open, role]);

  const modules = [...new Set(catalog.map((p) => p.module))];

  function toggle(id: string) {
    setSelected((cur) => cur.includes(id) ? cur.filter((x) => x !== id) : [...cur, id]);
  }

  function toggleModule(module: string) {
    const ids = catalog.filter((p) => p.module === module).map((p) => p.id);
    const allOn = ids.every((id) => selected.includes(id));
    setSelected((cur) => allOn
      ? cur.filter((id) => !ids.includes(id))
      : [...cur.filter((id) => !ids.includes(id)), ...ids]);
  }

  async function save(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    setError("");
    try {
      const res = await apiFetch(creating ? `${API_BASE}/api/roles` : `${API_BASE}/api/roles/${role.id}`, {
        method: creating ? "POST" : "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, description, permissions: selected }),
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        setError(typeof data.detail === "string" ? data.detail : "Could not save that role.");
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
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>{creating ? "Create role" : "Edit role"}</DialogTitle>
          <DialogDescription>
            A role is the set of permissions a console user holds.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={save} className="space-y-4">
          {error && (
            <p className="rounded-md bg-destructive/10 px-3 py-2 text-sm text-destructive">{error}</p>
          )}
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="space-y-1.5">
              <label className="text-sm font-medium" htmlFor="role-name">Role name</label>
              <Input id="role-name" value={name} onChange={(e) => setName(e.target.value)} required />
            </div>
            <div className="space-y-1.5">
              <label className="text-sm font-medium" htmlFor="role-desc">Description</label>
              <Input id="role-desc" value={description} onChange={(e) => setDescription(e.target.value)} />
            </div>
          </div>
          <div className="space-y-3">
            <div className="flex items-center gap-2">
              <KeyRound className="h-4 w-4 text-muted" />
              <h3 className="text-sm font-semibold">Permissions</h3>
              <span className="ml-auto text-xs text-muted">{selected.length} selected</span>
            </div>
            {modules.map((module) => {
              const perms = catalog.filter((p) => p.module === module);
              const allOn = perms.every((p) => selected.includes(p.id));
              return (
                <div key={module} className="rounded-lg border border-border p-4">
                  <div className="mb-3 flex items-center justify-between">
                    <h4 className="text-sm font-medium capitalize">{module.replace(/_/g, " ")}</h4>
                    <Button type="button" variant="ghost" size="sm" onClick={() => toggleModule(module)}>
                      {allOn ? "Deselect all" : "Select all"}
                    </Button>
                  </div>
                  <div className="grid gap-2 sm:grid-cols-2">
                    {perms.map((perm) => (
                      <label key={perm.id} className="flex cursor-pointer items-center gap-2 text-sm">
                        <Checkbox
                          checked={selected.includes(perm.id)}
                          onCheckedChange={() => toggle(perm.id)}
                        />
                        {perm.name}
                      </label>
                    ))}
                  </div>
                </div>
              );
            })}
          </div>
          <div className="flex justify-end gap-2">
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>Cancel</Button>
            <Button type="submit" disabled={saving || !name.trim()}>
              {saving ? "Saving…" : creating ? "Create role" : "Save"}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
