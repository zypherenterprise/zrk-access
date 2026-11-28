"use client";

import {
  createContext, useCallback, useContext, useEffect, useMemo, useRef, useState,
} from "react";
import { API_BASE } from "@/lib/api";
import { allows, canAccessRoute } from "@/lib/permissions";

/**
 * The one place the dashboard learns who is signed in.
 *
 * Before this, DashboardShell and TopBar each fired their own
 * GET /api/auth/check, two requests for one answer, and the sidebar could
 * render before the identity resolved. Now a single GET /api/auth/me feeds the
 * shell, the sidebar, the top bar and every settings section.
 */

export interface Identity {
  role: "admin" | "user" | "monitor" | "";
  bundle: string;
  permissions: string[];
  roleName: string;
  name: string;
  email: string;
  username: string;
  avatarUrl: string;
  /** The first account. Profile can change only the password. */
  primary: boolean;
}

interface AuthValue extends Identity {
  loading: boolean;
  authenticated: boolean;
  isAdmin: boolean;
  /** Permission check: `can("settings.edit")`. Administrator always passes. */
  can: (required: string) => boolean;
  /** Route check, used by the shell's guard and the sidebar filter. */
  canRoute: (pathname: string) => boolean;
  /** Re-read the identity, call after a profile edit so the top bar updates
   *  without a re-login. */
  refresh: () => Promise<Identity | null>;
}

const EMPTY: Identity = {
  role: "", bundle: "", permissions: [], roleName: "",
  name: "", email: "", username: "", avatarUrl: "", primary: false,
};

const AuthContext = createContext<AuthValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [identity, setIdentity] = useState<Identity>(EMPTY);
  const [loading, setLoading]   = useState(true);
  const alive = useRef(true);

  const refresh = useCallback(async (): Promise<Identity | null> => {
    try {
      const res = await fetch(`${API_BASE}/api/auth/me`, {
        credentials: "include",
        cache: "no-store",
      });
      if (!res.ok) {
        if (alive.current) { setIdentity(EMPTY); setLoading(false); }
        return null;
      }
      const d = await res.json();
      const next: Identity = {
        role:      d.role ?? "",
        bundle:    d.bundle ?? "",
        permissions: Array.isArray(d.permissions) ? d.permissions : [],
        roleName:  d.role_name ?? "",
        name:      d.name ?? "",
        email:     d.email ?? "",
        username:  d.username ?? "",
        avatarUrl: d.avatar_url ?? "",
        primary: Boolean(d.primary),
      };
      if (alive.current) { setIdentity(next); setLoading(false); }
      return next;
    } catch {
      if (alive.current) { setIdentity(EMPTY); setLoading(false); }
      return null;
    }
  }, []);

  useEffect(() => {
    alive.current = true;
    refresh();
    return () => { alive.current = false; };
  }, [refresh]);

  const value = useMemo<AuthValue>(() => ({
    ...identity,
    loading,
    authenticated: identity.role !== "",
    isAdmin:       identity.role === "admin",
    can:      (required: string) => allows(identity.permissions, required, identity.role === "admin"),
    canRoute: (pathname: string) => canAccessRoute(identity.permissions, pathname, identity.role === "admin"),
    refresh,
  }), [identity, loading, refresh]);

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside <AuthProvider>");
  return ctx;
}
