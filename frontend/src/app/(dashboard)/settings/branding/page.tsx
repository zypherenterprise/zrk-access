"use client";

import { BrandingCard } from "../sections/BrandingCard";

export default function BrandingSettingsPage() {
  return (
    <div className="space-y-4">
      <div>
        <h2 className="text-base font-semibold text-foreground">Branding</h2>
        <p className="mt-0.5 text-sm text-muted">
          The name and logo shown on the sign-in screen, the sidebar, and the gate kiosk.
        </p>
      </div>
      <BrandingCard />
    </div>
  );
}
