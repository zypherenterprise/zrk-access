"use client";

import { ZrkLoader } from "@/components/ui/zrk-loader";
import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { Eye, EyeOff, AlertCircle } from "lucide-react";
import { API_BASE } from "@/lib/api";
import { AuthShell } from "@/components/AuthShell";
import { hasBundle } from "@/lib/permissions";

type GateState = "loading" | "authenticated" | "locked";

const POLL_MS = 3000;
/** Dispatched by the monitor page Lock button to lock without a full reload. */
export const MONITOR_LOCK_EVENT = "vision-monitor-lock";

export function AccessGate({ children }: { children: ReactNode }) {
  const [gate, setGate]           = useState<GateState>("loading");
  const [pin, setPin]             = useState("");
  const [showPin, setShowPin]     = useState(false);
  const [busy, setBusy]           = useState(false);
  const [error, setError]         = useState<string | null>(null);
  const pinVersionRef             = useRef<number | null>(null);

  const lockGate = useCallback(() => {
    pinVersionRef.current = null;
    setGate("locked");
    setPin("");
    setError(null);
  }, []);

  const checkAuth = useCallback(async () => {
    try {
      // A signed-in console session (admin, or a user whose bundle includes the
      // Live Monitor) skips the PIN entirely. The PIN gate stays for anonymous
      // kiosk tablets, which have no account. Re-checked on the same poll as
      // everything else, so suspending a user drops them out within seconds.
      const meRes = await fetch(`${API_BASE}/api/auth/me`, {
        credentials: "include",
        cache: "no-store",
      });
      if (meRes.ok) {
        const me = await meRes.json();
        if (me.role === "admin" || (me.role === "user" && hasBundle(me.bundle, "viewer"))) {
          setGate("authenticated");
          return true;
        }
      }

      const verRes = await fetch(`${API_BASE}/api/auth/pin-version`, { cache: "no-store" });
      const serverVersion = verRes.ok
        ? ((await verRes.json()) as { version?: number }).version ?? 0
        : 0;

      // PIN rotated since this kiosk unlocked, force lock (even if cookie still present).
      if (pinVersionRef.current !== null && serverVersion > pinVersionRef.current) {
        await fetch(`${API_BASE}/api/auth/logout-monitor`, { method: "POST", credentials: "include" });
        lockGate();
        return false;
      }

      const authRes = await fetch(`${API_BASE}/api/auth/check-monitor`, { credentials: "include" });
      if (!authRes.ok) {
        lockGate();
        return false;
      }

      const data = await authRes.json();
      pinVersionRef.current = data.pin_version ?? serverVersion;
      setGate("authenticated");
      return true;
    } catch {
      lockGate();
      return false;
    }
  }, [lockGate]);

  useEffect(() => {
    checkAuth();
  }, [checkAuth]);

  useEffect(() => {
    if (gate !== "authenticated") return;
    const id = setInterval(() => { checkAuth(); }, POLL_MS);
    return () => clearInterval(id);
  }, [gate, checkAuth]);

  useEffect(() => {
    const onLock = () => { lockGate(); };
    window.addEventListener(MONITOR_LOCK_EVENT, onLock);
    return () => window.removeEventListener(MONITOR_LOCK_EVENT, onLock);
  }, [lockGate]);

  async function verifyPin(e: FormEvent) {
    e.preventDefault();
    const value = pin.trim();
    if (value.length < 4 || value.length > 6 || !/^\d+$/.test(value)) {
      setError("Enter a 4–6 digit PIN.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const res = await fetch(`${API_BASE}/api/auth/verify-pin`, {
        method:  "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body:    JSON.stringify({ pin: value }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.status === 429) {
        throw new Error(data.detail || "Too many attempts. Try again later.");
      }
      if (!res.ok) {
        throw new Error(data.detail || "Incorrect PIN");
      }
      pinVersionRef.current = data.pin_version ?? null;
      setPin("");
      setGate("authenticated");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setPin("");
    } finally {
      setBusy(false);
    }
  }

  if (gate === "loading") {
    return (
      <div className="min-h-screen bg-background flex items-center justify-center">
        <ZrkLoader size={32} />
      </div>
    );
  }

  if (gate === "authenticated") {
    return <>{children}</>;
  }

  return (
    <AuthShell
      eyebrow="Kiosk"
      title="Live monitor"
      subtitle="Gate kiosk unlock"
      hint="Enter the PIN set by your administrator in Settings → Security."
    >
      <form onSubmit={verifyPin} className="space-y-4" noValidate>
        <div>
          <label className="block text-xs font-semibold text-foreground mb-1.5" htmlFor="monitor-pin">
            Access PIN
          </label>
          <div className="relative">
            <input
              id="monitor-pin"
              type={showPin ? "text" : "password"}
              inputMode="numeric"
              autoComplete="off"
              maxLength={6}
              value={pin}
              onChange={(e) => setPin(e.target.value.replace(/\D/g, "").slice(0, 6))}
              placeholder="4–6 digits"
              required
              className="w-full h-9 rounded-md border border-border bg-card px-3 pr-9 text-sm text-foreground placeholder:text-muted focus:outline-none focus:ring-2 focus:ring-primary/25 focus:border-primary transition-colors tracking-widest font-mono"
            />
            <button
              type="button"
              onClick={() => setShowPin((v) => !v)}
              className="absolute right-2.5 top-1/2 -translate-y-1/2 text-muted hover:text-foreground transition-colors"
              tabIndex={-1}
            >
              {showPin ? <EyeOff size={14} strokeWidth={1.5} /> : <Eye size={14} strokeWidth={1.5} />}
            </button>
          </div>
        </div>

        {error && (
          <div className="flex items-center gap-2 bg-destructive/10 border border-destructive/20 rounded-md px-3 py-2.5 text-sm text-destructive">
            <AlertCircle size={14} strokeWidth={1.5} className="shrink-0" />
            {error}
          </div>
        )}

        <button
          type="submit"
          disabled={busy}
          className="w-full h-9 rounded-md bg-primary text-primary-foreground text-sm font-semibold hover:bg-primary/90 disabled:opacity-60 transition-colors flex items-center justify-center gap-2"
        >
          {busy ? (
            <>
              <ZrkLoader size={14} />
              Verifying…
            </>
          ) : "Unlock monitor"}
        </button>
      </form>
    </AuthShell>
  );
}
