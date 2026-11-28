"use client";

import { useBranding } from "@/lib/branding";

/**
 * The site name as plain text, for places that are otherwise server components
 * (the landing header) or that only need the word (the kiosk banner).
 *
 * Renders the default until the branding fetch lands, so nothing ever flashes
 * empty on a public page.
 */
export function BrandName({ className }: { className?: string }) {
  const { name } = useBranding();
  return <span className={className}>{name}</span>;
}
