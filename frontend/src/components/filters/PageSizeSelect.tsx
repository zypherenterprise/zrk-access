"use client";

import { PAGE_SIZE_OPTIONS } from "@/lib/pagination";

interface PageSizeSelectProps {
  value: string;
  onChange: (value: string) => void;
  /** Must be unique per page, two of these on one screen would collide. */
  id?: string;
  className?: string;
}

/** Shared "Entries per page" selector used by both Access Logs and Clips. */
export function PageSizeSelect({
  value, onChange, id = "page-size", className,
}: PageSizeSelectProps) {
  return (
    <div className={`flex items-center gap-1.5 ${className ?? ""}`}>
      <label htmlFor={id} className="text-xs text-muted whitespace-nowrap">
        Entries per page
      </label>
      <select
        id={id}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="h-8 text-xs font-medium border border-border rounded-md bg-card px-2.5 text-foreground hover:bg-accent focus:outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary transition-colors"
      >
        {PAGE_SIZE_OPTIONS.map((o) => (
          <option key={o.value} value={o.value}>{o.label}</option>
        ))}
      </select>
    </div>
  );
}
