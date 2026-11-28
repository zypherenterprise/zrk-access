"use client";

import { ZrkLoader } from "@/components/ui/zrk-loader";
import { useState, useCallback, useEffect } from "react";
import {
  Unlock, Lock, CheckCircle, XCircle, Wifi, Radio, RefreshCw, ShieldAlert,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardHeader, CardTitle, CardContent } from "@/components/ui/card";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { API_BASE as API } from "@/lib/api";
import { useAuth } from "@/lib/auth-context";
import Link from "next/link";
import { ArrowUpRight, Cpu } from "lucide-react";

interface DoorStatus {
  backend?: string;
  enabled: boolean;
  host: string;
  cmd_on: string;
  cmd_off: string;
  unlock_command?: string;
  lock_command?: string;
  unlocked: boolean;
  hw584_relay?: number;
}

type Action = "idle" | "unlock" | "lock";

export function HardwareSection() {
  const auth = useAuth();
  const [cfg, setCfg] = useState<DoorStatus | null>(null);
  const [action, setAction] = useState<Action>("idle");
  const [feedback, setFeedback] = useState<{ type: "success" | "error"; msg: string } | null>(null);

  const load = useCallback(async () => {
    try {
      const r = await fetch(`${API}/api/door`, { credentials: "include" });
      if (r.ok) setCfg(await r.json());
    } catch {}
  }, []);

  useEffect(() => { load(); }, [load]);

  const trigger = async (kind: "unlock" | "lock") => {
    setAction(kind);
    setFeedback(null);
    try {
      const r = await fetch(`${API}/api/door/${kind}`, { method: "POST", credentials: "include" });
      const d = await r.json();
      setFeedback({ type: d.success ? "success" : "error", msg: d.message ?? d.detail });
      await load();
    } catch {
      setFeedback({ type: "error", msg: "Cannot reach backend." });
    } finally {
      setAction("idle");
      setTimeout(() => setFeedback(null), 5000);
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-foreground">Hardware / Door</h2>
          <p className="text-sm text-muted mt-0.5">
            HW-584 Ethernet relay (HTTP GET by IP). Fires on authorized faces.
          </p>
        </div>
        <Button variant="outline" size="sm" onClick={load} className="gap-1.5">
          <RefreshCw size={13} /> Refresh
        </Button>
      </div>

      <div className="rounded-md border border-primary/20 bg-primary/5 px-3 py-2.5 text-xs text-foreground flex items-start gap-2">
        <Cpu size={14} strokeWidth={1.5} className="mt-0.5 shrink-0 text-primary" />
        <span>
          This is the single legacy door (configured via <code>.env</code>). For a
          multi-gate factory with several relay boards, add and assign each one from{" "}
          <Link href="/hardware" className="text-primary font-medium hover:underline inline-flex items-center gap-0.5">
            Hardware <ArrowUpRight size={11} />
          </Link>{" "}
          instead, cameras without an assigned relay keep using this default door. ZKTeco readers open their own lock and do not use these boards.
        </span>
      </div>

      <Card>
        <CardHeader>
          <div className="flex items-center justify-between">
            <CardTitle>HW-584 Status</CardTitle>
            <StatusBadge status={cfg?.enabled ? "online" : "offline"} />
          </div>
        </CardHeader>
        <CardContent className="space-y-3 text-sm">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div>
              <p className="text-[10px] font-semibold text-muted uppercase tracking-wide">Host</p>
              <p className="font-mono text-foreground mt-0.5">{cfg?.host || "-"}</p>
            </div>
            <div>
              <p className="text-[10px] font-semibold text-muted uppercase tracking-wide">Relay channel</p>
              <p className="font-mono text-foreground mt-0.5 text-xs break-all">
                {cfg?.hw584_relay != null ? String(cfg.hw584_relay) : "1"}
              </p>
            </div>
            <div>
              <p className="text-[10px] font-semibold text-muted uppercase tracking-wide">Unlock cmd</p>
              <p className="font-mono text-foreground mt-0.5">{cfg?.cmd_on || cfg?.unlock_command || "-"}</p>
            </div>
            <div>
              <p className="text-[10px] font-semibold text-muted uppercase tracking-wide">Lock cmd</p>
              <p className="font-mono text-foreground mt-0.5">{cfg?.cmd_off || cfg?.lock_command || "-"}</p>
            </div>
          </div>
          <p className="text-xs text-muted pt-2 border-t border-border">
            Set <code className="text-foreground">HW584_HOST</code> (stock{" "}
            <code className="text-foreground">192.168.1.4</code>) in{" "}
            <code className="text-foreground">.env</code>. The host needs{" "}
            <code className="text-foreground">192.168.1.3/24</code> on the NIC cabled to the board
           , see <code className="text-foreground">scripts/add-hw584-subnet.sh</code>.
            Optional: <code className="text-foreground">DOOR_ENABLED=0</code> to disable the legacy door.
          </p>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Manual Test</CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          {auth.isAdmin ? (
            <div className="flex flex-wrap gap-2">
              <Button
                variant="success"
                size="sm"
                disabled={!cfg?.enabled || action !== "idle"}
                onClick={() => trigger("unlock")}
                className="gap-2"
              >
                {action === "unlock" ? (
                  <ZrkLoader size={14} onPrimary />
                ) : <Unlock size={14} />}
                {cfg?.cmd_on || cfg?.unlock_command || "UNLOCK"}
              </Button>
              <Button
                variant="destructive"
                size="sm"
                disabled={!cfg?.enabled || action !== "idle"}
                onClick={() => trigger("lock")}
                className="gap-2"
              >
                {action === "lock" ? (
                  <ZrkLoader size={14} onPrimary />
                ) : <Lock size={14} />}
                {cfg?.cmd_off || cfg?.lock_command || "LOCK"}
              </Button>
            </div>
          ) : (
            <div className="flex items-start gap-2 px-3 py-2.5 rounded-md bg-accent/60 border border-border text-xs text-muted">
              <ShieldAlert size={14} strokeWidth={1.5} className="shrink-0 mt-0.5" />
              <p>
                Manual door control is restricted to administrators. Automatic unlocking
                on an authorized face is unaffected.
              </p>
            </div>
          )}

          {feedback && (
            <div className={`flex items-center gap-2 px-3 py-2.5 rounded-md text-sm ${
              feedback.type === "success"
                ? "bg-success/8 border border-success/20 text-success"
                : "bg-destructive/8 border border-destructive/20 text-destructive"
            }`}>
              {feedback.type === "success" ? <CheckCircle size={14} /> : <XCircle size={14} />}
              {feedback.msg}
            </div>
          )}

          <div className="flex items-start gap-2 text-xs text-muted pt-2 border-t border-border">
            <Radio size={14} className="mt-0.5 shrink-0" />
            <p>
              On authorized face (3 frames), backend sends{" "}
              <span className="font-semibold text-foreground">{cfg?.cmd_on || cfg?.unlock_command || "UNLOCK"}</span>.
              After ~5 s with no authorized face, it sends{" "}
              <span className="font-semibold text-foreground">{cfg?.cmd_off || cfg?.lock_command || "LOCK"}</span>.
            </p>
          </div>
          <div className="flex items-start gap-2 text-xs text-muted">
            <Wifi size={14} className="mt-0.5 shrink-0" />
            <p>HW-584 is LAN HTTP only. Unlock latches ON; lock is a real OFF.</p>
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
