"use client";

import { PageLoading } from "@/components/ui/zrk-loader";
import { useCallback, useEffect, useState } from "react";
import {
  Users, Check, X, RefreshCw, Trash2, UserPlus, ShieldCheck, Clock, Ban, AlertCircle,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Card, CardHeader, CardTitle, CardContent } from "@/components/ui/card";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import { API_BASE as API } from "@/lib/api";
import { ASSIGNABLE_BUNDLES, BUNDLE_INFO, bundleLabel, grantsFor, type AssignableBundle } from "@/lib/permissions";

interface ConsoleUser {
  id: number;
  email: string;
  name: string;
  bundle: string;
  status: "pending" | "approved" | "rejected" | "suspended";
  created_at: string;
  reviewed_by: string;
  last_login_at: string;
}

const STATUS_STYLES: Record<string, string> = {
  pending:   "bg-warning/10 text-warning border-warning/20",
  approved:  "bg-success/10 text-success border-success/20",
  rejected:  "bg-destructive/10 text-destructive border-destructive/20",
  suspended: "bg-muted/10 text-muted border-border",
};

/**
 * Picks a bundle AND states what it grants.
 *
 * An administrator should never have to infer access from a bundle name, and
 * the tiers are cumulative, "Operator" reads like it might replace Viewer
 * rather than extend it, so the inherited pages are spelled out too.
 */
function BundlePicker({
  value, onChange, idPrefix,
}: { value: AssignableBundle; onChange: (b: AssignableBundle) => void; idPrefix: string }) {
  return (
    <div className="space-y-2">
      {BUNDLE_INFO.map((b) => {
        const selected = value === b.id;
        return (
          <label
            key={b.id}
            htmlFor={`${idPrefix}-${b.id}`}
            className={`flex gap-2.5 p-3 rounded-md border cursor-pointer transition-colors ${
              selected ? "border-primary bg-primary-light" : "border-border hover:bg-accent"
            }`}
          >
            <input
              id={`${idPrefix}-${b.id}`}
              type="radio"
              name={`${idPrefix}-bundle`}
              checked={selected}
              onChange={() => onChange(b.id)}
              className="mt-0.5 accent-[var(--primary)]"
            />
            <div className="min-w-0">
              <p className="text-sm font-semibold text-foreground">{b.label}</p>
              <p className="text-xs text-muted mt-0.5">{b.summary}</p>
              <p className="text-xs text-foreground mt-1.5">
                <span className="text-muted">Can open:</span> {grantsFor(b.id).join(", ")}
              </p>
            </div>
          </label>
        );
      })}
    </div>
  );
}

function ApproveDialog({
  user, open, onClose, onDone,
}: { user: ConsoleUser | null; open: boolean; onClose: () => void; onDone: () => void }) {
  const [bundle, setBundle] = useState<AssignableBundle>("viewer");
  const [busy, setBusy]     = useState(false);
  const [error, setError]   = useState<string | null>(null);

  useEffect(() => { setBundle("viewer"); setError(null); }, [user, open]);

  async function approve() {
    if (!user) return;
    setBusy(true);
    setError(null);
    try {
      const r = await fetch(`${API}/api/users/${user.id}/approve`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ bundle }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || "Could not approve.");
      onDone();
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(v) => !v && onClose()}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>Approve {user?.name || user?.email}</DialogTitle>
          <DialogDescription>
            Choose what this account may open. You can change it later.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-4">
          <BundlePicker value={bundle} onChange={setBundle} idPrefix="approve" />
          {error && (
            <p className="flex items-center gap-2 text-sm text-destructive">
              <AlertCircle size={14} /> {error}
            </p>
          )}
          <div className="flex gap-2">
            <Button variant="outline" className="flex-1" onClick={onClose}>Cancel</Button>
            <Button className="flex-1" onClick={approve} disabled={busy}>
              {busy ? "Approving…" : "Approve"}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}

function CreateUserDialog({
  open, onClose, onDone,
}: { open: boolean; onClose: () => void; onDone: () => void }) {
  const [name, setName]         = useState("");
  const [email, setEmail]       = useState("");
  const [password, setPassword] = useState("");
  const [bundle, setBundle]     = useState<AssignableBundle>("viewer");
  const [busy, setBusy]         = useState(false);
  const [error, setError]       = useState<string | null>(null);

  useEffect(() => {
    setName(""); setEmail(""); setPassword(""); setBundle("viewer"); setError(null);
  }, [open]);

  async function create() {
    setBusy(true);
    setError(null);
    try {
      const r = await fetch(`${API}/api/users`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, email, password, bundle }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || "Could not create the account.");
      onDone();
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(v) => !v && onClose()}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>Add user</DialogTitle>
          <DialogDescription>
            Creates an approved account directly, no sign-up request needed.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <Input placeholder="Full name" value={name} onChange={(e) => setName(e.target.value)} />
          <Input placeholder="Email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} />
          <Input
            placeholder="Temporary password (min 8 characters)"
            type="text"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
          <BundlePicker value={bundle} onChange={setBundle} idPrefix="create" />
          {error && (
            <p className="flex items-center gap-2 text-sm text-destructive">
              <AlertCircle size={14} /> {error}
            </p>
          )}
          <div className="flex gap-2 pt-1">
            <Button variant="outline" className="flex-1" onClick={onClose}>Cancel</Button>
            <Button className="flex-1" onClick={create} disabled={busy || !name || !email || !password}>
              {busy ? "Creating…" : "Create account"}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}

export function UserManagement() {
  const [users, setUsers]     = useState<ConsoleUser[]>([]);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId]   = useState<number | null>(null);
  const [approving, setApproving] = useState<ConsoleUser | null>(null);
  const [creating, setCreating]   = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const r = await fetch(`${API}/api/users`, { credentials: "include" });
      if (r.ok) setUsers((await r.json()).users ?? []);
    } catch {}
    finally { setLoading(false); }
  }, []);

  useEffect(() => { load(); }, [load]);

  async function act(id: number, init: RequestInit, path = "") {
    setBusyId(id);
    try {
      await fetch(`${API}/api/users/${id}${path}`, { credentials: "include", ...init });
      await load();
    } catch {}
    finally { setBusyId(null); }
  }

  const patch = (id: number, body: Record<string, string>) =>
    act(id, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });

  const pending = users.filter((u) => u.status === "pending");

  return (
    <>
      <Card>
        <CardHeader className="pb-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <CardTitle className="text-sm font-semibold flex items-center gap-2">
              <Users size={16} strokeWidth={1.5} className="text-primary" />
              User access
              {pending.length > 0 && (
                <span className="ml-1 px-1.5 py-0.5 rounded-full bg-warning/15 text-warning text-[11px] font-semibold">
                  {pending.length} awaiting review
                </span>
              )}
            </CardTitle>
            <div className="flex items-center gap-2">
              <Button variant="outline" size="sm" onClick={load} className="gap-1.5">
                <RefreshCw size={13} /> Refresh
              </Button>
              <Button size="sm" onClick={() => setCreating(true)} className="gap-1.5">
                <UserPlus size={14} /> Add user
              </Button>
            </div>
          </div>
        </CardHeader>
        <CardContent className="space-y-3">
          <p className="text-xs text-muted leading-relaxed">
            People who sign up appear here as <strong>pending</strong> and cannot sign in
            until you approve them. Changing or withdrawing access takes effect
            immediately, the account&apos;s existing sessions stop working on their next
            request. Administrator access is not assignable here; change the administrator
            email and password from <strong>Profile</strong> in the top bar.
          </p>

          {loading ? (
            <PageLoading />
          ) : users.length === 0 ? (
            <div className="text-center py-10 border border-border rounded-lg">
              <Users size={22} strokeWidth={1.5} className="text-muted mx-auto mb-2" />
              <p className="text-sm font-medium text-foreground">No user accounts yet</p>
              <p className="text-xs text-muted mt-1">
                Users appear here when they request access from the sign-up page.
              </p>
            </div>
          ) : (
            <div className="border border-border rounded-lg overflow-hidden">
              <div className="table-scroll">
                <table className="w-full text-sm min-w-[640px]">
                  <thead>
                    <tr className="bg-accent/70 border-b border-border">
                      <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">User</th>
                      <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Status</th>
                      <th className="h-10 px-4 text-left text-xs font-semibold text-muted uppercase tracking-wide">Access</th>
                      <th className="h-10 px-4 text-right text-xs font-semibold text-muted uppercase tracking-wide">Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {users.map((u) => (
                      <tr key={u.id} className="border-b border-border last:border-0 hover:bg-accent/50 transition-colors">
                        <td className="px-4 py-3">
                          <p className="font-medium text-foreground">{u.name || "-"}</p>
                          <p className="text-xs text-muted break-all">{u.email}</p>
                        </td>
                        <td className="px-4 py-3">
                          <span className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full border text-[11px] font-medium capitalize ${STATUS_STYLES[u.status]}`}>
                            {u.status === "pending" && <Clock size={10} />}
                            {u.status === "approved" && <ShieldCheck size={10} />}
                            {u.status === "suspended" && <Ban size={10} />}
                            {u.status === "rejected" && <X size={10} />}
                            {u.status}
                          </span>
                        </td>
                        <td className="px-4 py-3">
                          {u.status === "approved" ? (
                            <select
                              value={u.bundle}
                              disabled={busyId === u.id}
                              onChange={(e) => patch(u.id, { bundle: e.target.value })}
                              className="h-8 rounded-md border border-border bg-card px-2 text-xs text-foreground focus:outline-none focus:ring-2 focus:ring-primary/25"
                            >
                              {ASSIGNABLE_BUNDLES.map((b) => (
                                <option key={b} value={b}>{bundleLabel(b)}</option>
                              ))}
                            </select>
                          ) : (
                            <span className="text-xs text-muted">, </span>
                          )}
                        </td>
                        <td className="px-4 py-3">
                          <div className="flex items-center gap-1 justify-end">
                            {u.status === "pending" && (
                              <>
                                <Button
                                  size="sm" variant="ghost" disabled={busyId === u.id}
                                  className="h-7 px-2 text-success hover:bg-success/10 gap-1"
                                  onClick={() => setApproving(u)}
                                >
                                  <Check size={13} /> Approve
                                </Button>
                                <Button
                                  size="sm" variant="ghost" disabled={busyId === u.id}
                                  className="h-7 px-2 text-muted hover:text-destructive hover:bg-destructive/10 gap-1"
                                  onClick={() => act(u.id, { method: "POST" }, "/reject")}
                                >
                                  <X size={13} /> Reject
                                </Button>
                              </>
                            )}
                            {u.status === "approved" && (
                              <Button
                                size="sm" variant="ghost" disabled={busyId === u.id}
                                className="h-7 px-2 text-muted hover:text-warning hover:bg-warning/10 gap-1"
                                onClick={() => patch(u.id, { status: "suspended" })}
                                title="Withdraw access without deleting the account"
                              >
                                <Ban size={13} /> Suspend
                              </Button>
                            )}
                            {(u.status === "suspended" || u.status === "rejected") && (
                              <Button
                                size="sm" variant="ghost" disabled={busyId === u.id}
                                className="h-7 px-2 text-success hover:bg-success/10 gap-1"
                                onClick={() => setApproving(u)}
                              >
                                <Check size={13} /> Reinstate
                              </Button>
                            )}
                            <Button
                              size="sm" variant="ghost" disabled={busyId === u.id}
                              className="h-7 w-7 p-0 text-muted hover:text-destructive hover:bg-destructive/10"
                              title="Delete account"
                              onClick={() => {
                                if (confirm(`Delete the account for ${u.email}? This cannot be undone.`)) {
                                  act(u.id, { method: "DELETE" });
                                }
                              }}
                            >
                              <Trash2 size={13} />
                            </Button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </CardContent>
      </Card>

      <ApproveDialog
        user={approving}
        open={approving !== null}
        onClose={() => setApproving(null)}
        onDone={load}
      />
      <CreateUserDialog open={creating} onClose={() => setCreating(false)} onDone={load} />
    </>
  );
}
