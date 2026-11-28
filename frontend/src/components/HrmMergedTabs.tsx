"use client";

import Link from "next/link";
import { ClipboardList, Clock3, ScrollText, Unlock } from "lucide-react";
import { cn } from "@/lib/utils";

/** Attendance daily sheet + raw punch event list share one sidebar entry. */
export function HrmAttendanceTabs({ active }: { active: "sheet" | "punches" }) {
  return (
    <div className="flex items-center border border-border rounded-md overflow-hidden w-fit">
      <Link
        href="/hrm/attendance"
        className={cn(
          "inline-flex items-center gap-1.5 px-3.5 py-2 text-xs font-medium transition-colors",
          active === "sheet" ? "bg-primary text-primary-foreground" : "bg-card text-muted hover:bg-accent",
        )}
      >
        <ClipboardList size={13} strokeWidth={1.5} /> Daily sheet
      </Link>
      <Link
        href="/hrm/logs"
        className={cn(
          "inline-flex items-center gap-1.5 px-3.5 py-2 text-xs font-medium transition-colors",
          active === "punches" ? "bg-primary text-primary-foreground" : "bg-card text-muted hover:bg-accent",
        )}
      >
        <ScrollText size={13} strokeWidth={1.5} /> Punch log
      </Link>
    </div>
  );
}

/** Attendance shifts + SpeedFace door Time Periods share one sidebar entry. */
export function HrmHoursTabs({ active }: { active: "shifts" | "access" }) {
  return (
    <div className="flex items-center border border-border rounded-md overflow-hidden w-fit">
      <Link
        href="/hrm/shifts"
        className={cn(
          "inline-flex items-center gap-1.5 px-3.5 py-2 text-xs font-medium transition-colors",
          active === "shifts" ? "bg-primary text-primary-foreground" : "bg-card text-muted hover:bg-accent",
        )}
      >
        <Clock3 size={13} strokeWidth={1.5} /> Attendance shifts
      </Link>
      <Link
        href="/hrm/access"
        className={cn(
          "inline-flex items-center gap-1.5 px-3.5 py-2 text-xs font-medium transition-colors",
          active === "access" ? "bg-primary text-primary-foreground" : "bg-card text-muted hover:bg-accent",
        )}
      >
        <Unlock size={13} strokeWidth={1.5} /> Door unlock
      </Link>
    </div>
  );
}
