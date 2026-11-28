"use client";

import { cn } from "@/lib/utils";
import { useBranding } from "@/lib/branding";

/** Square grain mark and the horizontal ZRK wordmark in frontend/public/logos. */
export const BRAND_MARK = "/logos/favicon.jpg";
export const BRAND_WORDMARK = "/logos/logo.webp";

interface AppLogoProps {
  size?: number;
  className?: string;
  /** Wide lockup. Falls back to the square mark once an admin uploads a logo. */
  variant?: "mark" | "wordmark";
}

/**
 * Site brand mark.
 *
 * Falls back to the bundled icon (also the browser tab icon) until an
 * administrator uploads a logo in Settings > Admin > Branding. The fallback
 * matters: this renders on the login screen and the kiosk, where a failed
 * branding fetch must not leave a blank square.
 */
export function AppLogo({ size = 32, className, variant = "mark" }: AppLogoProps) {
  const { logoUrl, name } = useBranding();
  if (variant === "wordmark" && !logoUrl) {
    return (
      // eslint-disable-next-line @next/next/no-img-element
      <img
        src={BRAND_WORDMARK}
        alt={name || "ZRK Access"}
        className={cn(
          "shrink-0 h-9 w-auto max-w-[168px] object-contain object-left bg-white rounded-md px-1.5 py-1",
          className,
        )}
      />
    );
  }
  return (
    // eslint-disable-next-line @next/next/no-img-element
    <img
      src={logoUrl || BRAND_MARK}
      alt={name || "ZRK Access"}
      width={size}
      height={size}
      className={cn("shrink-0 object-contain bg-white", className)}
      style={{ width: size, height: size }}
    />
  );
}
