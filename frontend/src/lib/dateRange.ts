/**
 * Shared date/time range filter logic for Access Logs + Clips.
 *
 * Three ways an admin can scope a query, all resolving to the same UTC
 * "YYYY-MM-DD HH:MM:SS" strings the backend already accepts as `start`/`end`:
 *   - relative/day presets  (last 30 min … last 30 days, today, yesterday)
 *   - a single calendar date (full day, with prev/next day stepping)
 *   - a fully custom range, with independent date + time (minute) pickers
 */

export type DateRangeMode =
  | "all" | "30m" | "1h" | "6h" | "12h"
  | "today" | "yesterday" | "7d" | "30d"
  | "date" | "custom";

export interface DateRangeFields {
  specificDate: string; // yyyy-mm-dd
  startDate:    string; // yyyy-mm-dd
  startTime:    string; // HH:MM
  endDate:      string; // yyyy-mm-dd
  endTime:      string; // HH:MM
}

export const EMPTY_DATE_RANGE_FIELDS: DateRangeFields = {
  specificDate: "",
  startDate:    "",
  startTime:    "",
  endDate:      "",
  endTime:      "",
};

export const DATE_RANGE_PRESETS: {
  value: DateRangeMode; label: string; group: "quick" | "day" | "custom";
}[] = [
  { value: "all",       label: "All Time",         group: "quick"  },
  { value: "30m",       label: "Last 30 Minutes",  group: "quick"  },
  { value: "1h",        label: "Last 1 Hour",      group: "quick"  },
  { value: "6h",        label: "Last 6 Hours",     group: "quick"  },
  { value: "12h",       label: "Last 12 Hours",    group: "quick"  },
  { value: "today",     label: "Today",            group: "day"    },
  { value: "yesterday", label: "Yesterday",        group: "day"    },
  { value: "7d",        label: "Last 7 Days",      group: "day"    },
  { value: "30d",       label: "Last 30 Days",     group: "day"    },
  { value: "date",      label: "Specific Date…",   group: "custom" },
  { value: "custom",    label: "Custom Range…",    group: "custom" },
];

/** Format a Date as a UTC SQL timestamp "YYYY-MM-DD HH:MM:SS". */
function toUtcSql(d: Date): string {
  return d.toISOString().slice(0, 19).replace("T", " ");
}

function combineLocal(date: string, time: string, fallbackTime: string): Date | null {
  if (!date) return null;
  const t = time || fallbackTime;
  const d = new Date(`${date}T${t}:00`);
  return Number.isNaN(d.getTime()) ? null : d;
}

/** Resolve a mode (+ its fields, when relevant) to UTC {start, end} SQL strings. */
export function computeDateRange(mode: DateRangeMode, fields: DateRangeFields): { start: string; end: string } {
  const now = new Date();
  const minuteMs = 60_000;
  const hourMs   = 60 * minuteMs;
  switch (mode) {
    case "30m": return { start: toUtcSql(new Date(now.getTime() - 30 * minuteMs)), end: toUtcSql(now) };
    case "1h":  return { start: toUtcSql(new Date(now.getTime() - hourMs)),        end: toUtcSql(now) };
    case "6h":  return { start: toUtcSql(new Date(now.getTime() - 6 * hourMs)),    end: toUtcSql(now) };
    case "12h": return { start: toUtcSql(new Date(now.getTime() - 12 * hourMs)),   end: toUtcSql(now) };
    case "today": {
      const s = new Date(); s.setHours(0, 0, 0, 0);
      return { start: toUtcSql(s), end: toUtcSql(now) };
    }
    case "yesterday": {
      const s = new Date(); s.setDate(s.getDate() - 1); s.setHours(0, 0, 0, 0);
      const e = new Date(); e.setHours(0, 0, 0, 0);
      return { start: toUtcSql(s), end: toUtcSql(e) };
    }
    case "7d": {
      const s = new Date(); s.setDate(s.getDate() - 7);
      return { start: toUtcSql(s), end: toUtcSql(now) };
    }
    case "30d": {
      const s = new Date(); s.setDate(s.getDate() - 30);
      return { start: toUtcSql(s), end: toUtcSql(now) };
    }
    case "date": {
      if (!fields.specificDate) return { start: "", end: "" };
      const s = new Date(`${fields.specificDate}T00:00:00`);
      const e = new Date(`${fields.specificDate}T23:59:59`);
      if (Number.isNaN(s.getTime())) return { start: "", end: "" };
      return { start: toUtcSql(s), end: toUtcSql(e) };
    }
    case "custom": {
      const s = combineLocal(fields.startDate, fields.startTime, "00:00");
      const e = combineLocal(fields.endDate,   fields.endTime,   "23:59");
      return { start: s ? toUtcSql(s) : "", end: e ? toUtcSql(e) : "" };
    }
    default: // "all"
      return { start: "", end: "" };
  }
}

/** yyyy-mm-dd, `deltaDays` from `dateStr` (or from today if empty). Used by the ‹ Prev / Next › day steppers. */
export function shiftSpecificDate(dateStr: string, deltaDays: number): string {
  const base = dateStr ? new Date(`${dateStr}T00:00:00`) : new Date();
  base.setDate(base.getDate() + deltaDays);
  return base.toISOString().slice(0, 10);
}

/** Today as yyyy-mm-dd, for defaulting the "Specific Date" picker. */
export function todayDateStr(): string {
  return new Date().toISOString().slice(0, 10);
}

/** Human-readable summary of the active range, for a small "as of" label. */
export function describeDateRange(mode: DateRangeMode, fields: DateRangeFields): string {
  const preset = DATE_RANGE_PRESETS.find((p) => p.value === mode);
  if (mode === "date") return fields.specificDate ? fields.specificDate : "Pick a date";
  if (mode === "custom") {
    const from = fields.startDate ? `${fields.startDate} ${fields.startTime || "00:00"}` : "…";
    const to   = fields.endDate   ? `${fields.endDate} ${fields.endTime || "23:59"}`     : "…";
    return `${from} → ${to}`;
  }
  return preset?.label ?? "All Time";
}
