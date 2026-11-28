"use client";

import Link from "next/link";
import { Car, Forklift } from "lucide-react";
import { cn } from "@/lib/utils";

/** Vehicles + Lifters share one sidebar entry; this switches between the two pages. */
export function FleetKindTabs({ active }: { active: "vehicles" | "lifters" }) {
  return (
    <div className="flex items-center border border-border rounded-md overflow-hidden w-fit">
      <Link
        href="/vehicles"
        className={cn(
          "inline-flex items-center gap-1.5 px-3.5 py-2 text-xs font-medium transition-colors",
          active === "vehicles" ? "bg-primary text-primary-foreground" : "bg-card text-muted hover:bg-accent",
        )}
      >
        <Car size={13} strokeWidth={1.5} /> Vehicles
      </Link>
      <Link
        href="/lifters"
        className={cn(
          "inline-flex items-center gap-1.5 px-3.5 py-2 text-xs font-medium transition-colors",
          active === "lifters" ? "bg-primary text-primary-foreground" : "bg-card text-muted hover:bg-accent",
        )}
      >
        <Forklift size={13} strokeWidth={1.5} /> Lifters
      </Link>
    </div>
  );
}
