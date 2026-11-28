"use client";

import { usePathname } from "next/navigation";

/**
 * Re-fires an enter animation on every route change by keying the wrapper on the
 * pathname. Enter-only (App Router keeps no exit phase without a motion library);
 * `motion-safe:` respects prefers-reduced-motion.
 */
export function PageTransition({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  return (
    <div key={pathname} className="motion-safe:animate-slide-up">
      {children}
    </div>
  );
}
