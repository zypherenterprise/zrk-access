"use client";

import { ZrkLoader } from "@/components/ui/zrk-loader";
import { useEffect, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { Sidebar } from "@/components/layout/Sidebar";
import { TopBar } from "@/components/layout/TopBar";
import { PageTransition } from "@/components/layout/PageTransition";
import { PageSearchProvider } from "@/lib/page-search";
import { isStandalonePwa } from "@/lib/pwa";
import { useAuth } from "@/lib/auth-context";
import { landingRouteFor } from "@/lib/permissions";

export function DashboardShell({ children }: { children: React.ReactNode }) {
  const router   = useRouter();
  const pathname = usePathname();
  const auth     = useAuth();
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [standalone, setStandalone]   = useState<boolean | null>(null);

  useEffect(() => {
    // Installed PWA = kiosk surface. Even with a valid session cookie (e.g.
    // carried over from a prior browser login), the dashboard must never
    // render inside the standalone window, only /monitor may. A user account
    // must not become a way to resurrect the dashboard on a wall-mounted
    // tablet, so this is checked independently of who is signed in.
    setStandalone(isStandalonePwa());
  }, []);

  // Derived, not stored: a stored `ready` flag stays true across navigations,
  // so moving to a route above your bundle would render that page for a frame
  // before the redirect landed.
  const denied =
    standalone === null || standalone || auth.loading ||
    !auth.authenticated || auth.role === "monitor" ||
    !auth.canRoute(pathname);

  useEffect(() => {
    if (standalone === null) return;
    if (standalone) { router.replace("/monitor"); return; }
    if (auth.loading) return;

    // Signed out, or holding only a monitor-PIN session (which is not a
    // dashboard identity) -> back to the appropriate login.
    if (!auth.authenticated || auth.role === "monitor") {
      const login = "/";
      router.replace(`${login}?next=${encodeURIComponent(pathname)}`);
      return;
    }

    // Signed in, but this route is above their bundle. The backend would 403
    // every call on the page anyway; redirecting keeps them out of a shell that
    // renders nothing but errors.
    if (!auth.canRoute(pathname)) {
      router.replace(landingRouteFor(auth.permissions, auth.isAdmin));
    }
  }, [pathname, router, auth, standalone]);

  if (denied) {
    return (
      <div className="min-h-[100dvh] flex items-center justify-center bg-background">
        <ZrkLoader size={32} />
      </div>
    );
  }

  return (
    <PageSearchProvider>
    <ShellFrame
      sidebarOpen={sidebarOpen}
      setSidebarOpen={setSidebarOpen}
    >
      {children}
    </ShellFrame>
    </PageSearchProvider>
  );
}

function ShellFrame({
  sidebarOpen, setSidebarOpen, children,
}: {
  sidebarOpen: boolean;
  setSidebarOpen: (v: boolean) => void;
  children: React.ReactNode;
}) {
  return (
    <div className="flex h-[100dvh] overflow-hidden" style={{ backgroundColor: "var(--page-bg)" }}>
      {sidebarOpen && (
        <button
          type="button"
          aria-label="Close navigation"
          className="fixed inset-0 z-30 bg-black/60 lg:hidden"
          onClick={() => setSidebarOpen(false)}
        />
      )}

      <Sidebar
        open={sidebarOpen}
        onClose={() => setSidebarOpen(false)}
      />

      <div className="flex min-h-0 min-w-0 flex-1 flex-col lg:ml-[260px]">
        <TopBar onMenuClick={() => setSidebarOpen(true)} />
        <main className="min-h-0 flex-1 overflow-auto overscroll-contain p-2 sm:p-4 lg:p-6">
          <div
            className="flex min-h-full min-w-0 flex-col rounded-xl border p-3 sm:rounded-2xl sm:p-5 lg:rounded-3xl lg:p-8"
            style={{ backgroundColor: "var(--content-bg)", borderColor: "var(--surface-border)", color: "hsl(var(--foreground))" }}
          >
            <div className="min-w-0 flex-1">
              <PageTransition>{children}</PageTransition>
            </div>
            <footer className="mt-auto border-t pt-4" style={{ borderColor: "var(--surface-border)" }}>
              <p className="text-center text-xs text-muted">ZRK · Access control</p>
            </footer>
          </div>
        </main>
      </div>
    </div>
  );
}
