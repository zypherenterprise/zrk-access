"use client";

import {
  createContext, useCallback, useContext, useEffect, useMemo, useState,
} from "react";
import { API_BASE } from "@/lib/api";

/**
 * The deployment's identity, the facility or company name and logo shown in
 * the sidebar, on the login screens and on the kiosk.
 *
 * Deliberately NOT the same thing as a user's profile: /api/profile is "who is
 * signed in", this is "whose building is this". Reading it is public, because
 * the login screen has to render the logo before anyone has a session.
 */

export interface Branding {
  name: string;
  tagline: string;
  logoUrl: string;
  /** Cache-buster for the tab favicon / PWA icons (file mtime + save nonce). */
  logoVersion: string;
}

export const DEFAULT_BRANDING: Branding = {
  name: "ZRK Access",
  tagline: "MDF & Particleboard",
  logoUrl: "",
  logoVersion: "",
};

interface BrandingValue extends Branding {
  refresh: () => Promise<void>;
}

const BrandingContext = createContext<BrandingValue | null>(null);

/** Bumped on every successful save so <img> reloads, the logo URL is stable,
 *  so without a cache-buster the browser keeps showing the previous file. */
let logoNonce = 0;

async function fetchBranding(): Promise<Branding> {
  const res = await fetch(`${API_BASE}/api/branding`, { cache: "no-store" });
  if (!res.ok) return DEFAULT_BRANDING;
  const d = await res.json();
  return {
    name: d.name || DEFAULT_BRANDING.name,
    tagline: d.tagline ?? DEFAULT_BRANDING.tagline,
    logoUrl: d.logo_url ? `${API_BASE}${d.logo_url}?v=${logoNonce}` : "",
    logoVersion: d.logo_url ? `${d.logo_version || "0"}-${logoNonce}` : "",
  };
}

export function BrandingProvider({ children }: { children: React.ReactNode }) {
  const [branding, setBranding] = useState<Branding>(DEFAULT_BRANDING);

  const refresh = useCallback(async () => {
    logoNonce += 1;
    try {
      setBranding(await fetchBranding());
    } catch {
      /* keep whatever we have; the default is always renderable */
    }
  }, []);

  useEffect(() => {
    let alive = true;
    fetchBranding()
      .then((b) => { if (alive) setBranding(b); })
      .catch(() => {});
    return () => { alive = false; };
  }, []);

  const value = useMemo(() => ({ ...branding, refresh }), [branding, refresh]);
  return <BrandingContext.Provider value={value}>{children}</BrandingContext.Provider>;
}

/**
 * The root layout wraps the whole app in BrandingProvider. This still
 * self-fetches if a component is ever rendered outside that tree.
 */
export function useBranding(): BrandingValue {
  const ctx = useContext(BrandingContext);
  const [standalone, setStandalone] = useState<Branding>(DEFAULT_BRANDING);

  useEffect(() => {
    if (ctx) return;
    let alive = true;
    fetchBranding()
      .then((b) => { if (alive) setStandalone(b); })
      .catch(() => {});
    return () => { alive = false; };
  }, [ctx]);

  return ctx ?? { ...standalone, refresh: async () => {} };
}
