"use client";

import { useEffect, useState, type ReactNode } from "react";
import { ChevronDown, ChevronUp, Filter } from "lucide-react";
import { Card } from "@/components/ui/card";
import { cn } from "@/lib/utils";

export function FiltersCard({
  title = "Filters",
  defaultOpen = true,
  children,
  className,
}: {
  title?: string;
  defaultOpen?: boolean;
  children: ReactNode;
  className?: string;
}) {
  const [open, setOpen] = useState(defaultOpen);

  useEffect(() => {
    if (window.innerWidth < 768) setOpen(false);
  }, []);

  return (
    <Card className={cn("overflow-hidden", className)}>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center gap-2 p-4 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-foreground"
        aria-expanded={open}
      >
        <Filter className="h-4 w-4 text-muted" aria-hidden />
        <span className="text-sm font-semibold text-foreground">{title}</span>
        {open ? (
          <ChevronUp className="ml-auto h-4 w-4 text-muted" />
        ) : (
          <ChevronDown className="ml-auto h-4 w-4 text-muted" />
        )}
      </button>
      {open ? <div className="border-t border-border px-4 pb-4 pt-4">{children}</div> : null}
    </Card>
  );
}
