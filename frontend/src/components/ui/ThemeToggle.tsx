"use client";

import { Sun, Moon } from "lucide-react";
import { useTheme } from "@/lib/theme";

/** Compact icon control for the top bar. */
export function ThemeToggle() {
  const { resolved, toggle } = useTheme();
  const Icon = resolved === "dark" ? Sun : Moon;
  const next = resolved === "dark" ? "light" : "dark";

  return (
    <button
      type="button"
      onClick={toggle}
      className="p-2 rounded-md text-[var(--shell-text-muted)] hover:bg-[var(--shell-hover)] hover:text-[var(--shell-text)] transition-colors"
      aria-label={`Switch to ${next} mode`}
      title={`Switch to ${next} mode`}
    >
      <Icon size={17} strokeWidth={1.5} />
    </button>
  );
}
