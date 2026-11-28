"use client";

import {
  createContext, useCallback, useContext, useEffect, useState, Suspense,
} from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";

interface PageSearchContextValue {
  query: string;
  setQuery: (q: string) => void;
  placeholder: string;
}

const PageSearchContext = createContext<PageSearchContextValue | null>(null);

const PLACEHOLDERS: Record<string, string> = {
  "/dashboard":    "Search recent events…",
  "/employees":    "Search people by name, ID, or PIN…",
  "/vehicles":     "Search vehicles by plate or owner…",
  "/lifters":      "Search lifters by tag number or name…",
  "/access-logs":  "Search by name or gate…",
  "/alerts":       "Search alerts…",
  "/cameras":      "Search cameras…",
  "/hardware":     "Search relay boards…",
  "/hrm/attendance": "Search attendance by name, ID, or PIN…",
  "/hrm/logs": "Search punches by name, PIN, reader, or zone…",
  "/hrm/devices":  "Search SpeedFace by serial, IP, or zone…",
  "/hrm/shifts":   "Search shifts by name or area…",
  "/hrm/access":   "Search door unlock schedules by area…",
  "/zones":        "Search zones…",
};

/** Routes that render search inline above their content instead of in the TopBar. */
export const INLINE_SEARCH_PATHS = new Set([
  "/employees",
  "/vehicles",
  "/lifters",
  "/access-logs",
  "/alerts",
  "/cameras",
  "/hardware",
  "/hrm/attendance",
  "/hrm/logs",
  "/hrm/devices",
  "/hrm/access",
  "/hrm/shifts",
  "/zones",
  "/settings",
]);

export function hideTopBarSearch(pathname: string): boolean {
  if (pathname === "/settings" || pathname.startsWith("/settings/")) return true;
  if (pathname === "/users" || pathname.startsWith("/users/")) return true;
  if (pathname === "/roles" || pathname.startsWith("/roles/")) return true;
  return INLINE_SEARCH_PATHS.has(pathname);
}

export function usePageSearch() {
  const ctx = useContext(PageSearchContext);
  if (!ctx) {
    return { query: "", setQuery: () => {}, placeholder: "Search…" };
  }
  return ctx;
}

function PageSearchProviderInner({ children }: { children: React.ReactNode }) {
  const pathname     = usePathname();
  const router       = useRouter();
  const searchParams = useSearchParams();
  const [query, setQueryState] = useState(() => searchParams.get("q") ?? "");

  useEffect(() => {
    setQueryState(searchParams.get("q") ?? "");
  }, [searchParams]);

  const setQuery = useCallback((q: string) => {
    setQueryState(q);
    const params = new URLSearchParams(searchParams.toString());
    const trimmed = q.trim();
    if (trimmed) params.set("q", trimmed);
    else params.delete("q");
    const qs = params.toString();
    router.replace(qs ? `${pathname}?${qs}` : pathname, { scroll: false });
  }, [pathname, router, searchParams]);

  const placeholder = PLACEHOLDERS[pathname] ?? "Search…";

  return (
    <PageSearchContext.Provider value={{ query, setQuery, placeholder }}>
      {children}
    </PageSearchContext.Provider>
  );
}

export function PageSearchProvider({ children }: { children: React.ReactNode }) {
  return (
    <Suspense fallback={null}>
      <PageSearchProviderInner>{children}</PageSearchProviderInner>
    </Suspense>
  );
}
