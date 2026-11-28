"use client";

import { useAuth } from "@/lib/auth-context";
import { ProfileCard } from "./ProfileCard";
import { BrandingCard } from "./BrandingCard";

/**
 * Account + administration. Three distinct things, in order of scope:
 *
 *   1. ProfileCard   . YOUR name and picture (shown in the top bar).
 *   2. BrandingCard  , the SITE's name and logo (shown in the sidebar, on the
 *                       sign-in screens and the kiosk). Administrator only.
 *   3. UserManagement, who else may sign in. Administrator only, so a Manager
 *                       cannot grant themselves more access. The backend
 *                       enforces the same split; hiding the panels just avoids
 *                       rendering UI whose every call would 403.
 */
export function AdminSection() {
  const auth = useAuth();

  return (
    <div className="space-y-4">
      <div>
        <h2 className="text-base font-semibold text-foreground">Admin</h2>
        <p className="text-sm text-muted mt-0.5">
          {auth.isAdmin
            ? "Your account and how this site is branded. People and roles live under Users."
            : "Your account details."}
        </p>
      </div>

      <ProfileCard />

      {auth.isAdmin && <BrandingCard />}
    </div>
  );
}
