"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { KeyRound, ShieldCheck, CheckCircle, AlertCircle } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Card, CardHeader, CardTitle, CardContent } from "@/components/ui/card";
import { API_BASE } from "@/lib/api";

type SaveStatus = "idle" | "saving" | "saved" | "error";

export function SecuritySection() {
  const [pin, setPin]               = useState("");
  const [confirmPin, setConfirmPin] = useState("");
  const [updatedAt, setUpdatedAt]   = useState<string | null>(null);
  const [saveStatus, setSaveStatus] = useState<SaveStatus>("idle");
  const [error, setError]           = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const res = await fetch(`${API_BASE}/api/settings/monitor-pin`, { credentials: "include" });
      if (res.status === 403) {
        setError("Your access level does not permit changing the monitor PIN.");
        return;
      }
      if (res.ok) {
        const data = await res.json();
        setUpdatedAt(data.updated_at ?? null);
      }
    } catch {}
  }, []);

  useEffect(() => { load(); }, [load]);

  async function savePin(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setSaveStatus("saving");
    try {
      const res = await fetch(`${API_BASE}/api/settings/monitor-pin`, {
        method:  "PUT",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body:    JSON.stringify({ pin, confirm_pin: confirmPin }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "Could not update PIN.");
      setPin("");
      setConfirmPin("");
      setSaveStatus("saved");
      setError(null);
      await load();
      setTimeout(() => setSaveStatus("idle"), 3000);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setSaveStatus("error");
      setTimeout(() => setSaveStatus("idle"), 3000);
    }
  }

  return (
    <div className="space-y-4">
      <div>
        <h2 className="text-base font-semibold text-foreground">Security</h2>
        <p className="text-sm text-muted mt-0.5">
          Manage access credentials for the live monitor kiosk.
        </p>
      </div>

      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="text-sm font-semibold flex items-center gap-2">
            <KeyRound size={16} strokeWidth={1.5} className="text-primary" />
            Monitor PIN
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <p className="text-sm text-muted leading-relaxed">
            The PIN unlocks the <span className="font-medium text-foreground">Live Monitor</span> on
            gate tablets that have no account. It is stored securely (bcrypt-hashed) and takes
            effect immediately, no restart required. Signed-in users with Live Monitor access
            skip the PIN entirely.
          </p>

          {updatedAt && (
            <p className="text-xs text-muted flex items-center gap-1.5">
              <ShieldCheck size={12} strokeWidth={1.5} />
              Last changed: {updatedAt.replace(" ", " · ")} UTC
            </p>
          )}

          <form onSubmit={savePin} className="space-y-4 max-w-sm">
            <div>
              <label htmlFor="new-pin" className="block text-xs font-semibold text-foreground mb-1.5">
                New PIN
              </label>
              <Input
                id="new-pin"
                type="password"
                inputMode="numeric"
                maxLength={6}
                value={pin}
                onChange={(e) => setPin(e.target.value.replace(/\D/g, "").slice(0, 6))}
                placeholder="4–6 digits"
                className="font-mono tracking-widest"
                required
              />
            </div>
            <div>
              <label htmlFor="confirm-pin" className="block text-xs font-semibold text-foreground mb-1.5">
                Confirm PIN
              </label>
              <Input
                id="confirm-pin"
                type="password"
                inputMode="numeric"
                maxLength={6}
                value={confirmPin}
                onChange={(e) => setConfirmPin(e.target.value.replace(/\D/g, "").slice(0, 6))}
                placeholder="Re-enter PIN"
                className="font-mono tracking-widest"
                required
              />
            </div>

            {error && (
              <div className="flex items-center gap-2 text-sm text-destructive">
                <AlertCircle size={14} strokeWidth={1.5} className="shrink-0" />
                {error}
              </div>
            )}

            {saveStatus === "saved" && (
              <div className="flex items-center gap-2 text-sm text-success">
                <CheckCircle size={14} strokeWidth={1.5} className="shrink-0" />
                PIN updated. Live monitor screens will need the new PIN; your session stays active.
              </div>
            )}

            <Button type="submit" disabled={saveStatus === "saving"} className="h-9">
              {saveStatus === "saving" ? "Saving…" : "Update PIN"}
            </Button>
          </form>
        </CardContent>
      </Card>
    </div>
  );
}
