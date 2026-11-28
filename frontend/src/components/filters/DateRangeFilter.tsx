"use client";

import { ChevronLeft, ChevronRight, CalendarClock } from "lucide-react";
import {
  DATE_RANGE_PRESETS,
  DateRangeMode,
  DateRangeFields,
  shiftSpecificDate,
} from "@/lib/dateRange";

const inputCls =
  "h-8 text-xs border border-border rounded-md bg-card px-2.5 text-foreground focus:outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary transition-colors";
const selectCls = `${inputCls} font-medium hover:bg-accent`;
const stepBtnCls =
  "h-8 w-8 shrink-0 flex items-center justify-center border border-border rounded-md bg-card text-muted hover:bg-accent hover:text-foreground transition-colors";

interface DateRangeFilterProps {
  mode: DateRangeMode;
  fields: DateRangeFields;
  onModeChange: (mode: DateRangeMode) => void;
  onFieldChange: <K extends keyof DateRangeFields>(key: K, value: DateRangeFields[K]) => void;
  className?: string;
}

/**
 * Unified day / specific-date / minute-precise custom range picker.
 * Used by both Access Logs and Clips so admins get identical controls
 * in either section.
 */
export function DateRangeFilter({ mode, fields, onModeChange, onFieldChange, className }: DateRangeFilterProps) {
  return (
    <div className={`flex flex-col gap-2 ${className ?? ""}`}>
      <div className="flex items-center gap-2 flex-wrap">
        <select
          value={mode}
          onChange={(e) => onModeChange(e.target.value as DateRangeMode)}
          className={selectCls}
          aria-label="Date range"
        >
          <optgroup label="Quick ranges">
            {DATE_RANGE_PRESETS.filter((p) => p.group === "quick").map((p) => (
              <option key={p.value} value={p.value}>{p.label}</option>
            ))}
          </optgroup>
          <optgroup label="By day">
            {DATE_RANGE_PRESETS.filter((p) => p.group === "day").map((p) => (
              <option key={p.value} value={p.value}>{p.label}</option>
            ))}
          </optgroup>
          <optgroup label="Custom">
            {DATE_RANGE_PRESETS.filter((p) => p.group === "custom").map((p) => (
              <option key={p.value} value={p.value}>{p.label}</option>
            ))}
          </optgroup>
        </select>

        {mode === "date" && (
          <div className="flex items-center gap-1">
            <button
              type="button"
              title="Previous day"
              onClick={() => onFieldChange("specificDate", shiftSpecificDate(fields.specificDate, -1))}
              className={stepBtnCls}
            >
              <ChevronLeft size={14} />
            </button>
            <input
              type="date"
              value={fields.specificDate}
              onChange={(e) => onFieldChange("specificDate", e.target.value)}
              className={inputCls}
            />
            <button
              type="button"
              title="Next day"
              onClick={() => onFieldChange("specificDate", shiftSpecificDate(fields.specificDate, 1))}
              className={stepBtnCls}
            >
              <ChevronRight size={14} />
            </button>
          </div>
        )}
      </div>

      {mode === "custom" && (
        <div className="flex items-center gap-2 flex-wrap p-2.5 rounded-md border border-border bg-accent/40">
          <CalendarClock size={13} className="text-muted shrink-0" />
          <label className="text-xs text-muted">From</label>
          <input
            type="date"
            value={fields.startDate}
            onChange={(e) => onFieldChange("startDate", e.target.value)}
            className={inputCls}
          />
          <input
            type="time"
            step={60}
            value={fields.startTime}
            onChange={(e) => onFieldChange("startTime", e.target.value)}
            className={inputCls}
            title="Start time (hh:mm)"
          />
          <span className="text-xs text-muted">to</span>
          <input
            type="date"
            value={fields.endDate}
            onChange={(e) => onFieldChange("endDate", e.target.value)}
            className={inputCls}
          />
          <input
            type="time"
            step={60}
            value={fields.endTime}
            onChange={(e) => onFieldChange("endTime", e.target.value)}
            className={inputCls}
            title="End time (hh:mm)"
          />
          <span className="text-[11px] text-muted">Leave time blank for full day</span>
        </div>
      )}
    </div>
  );
}
