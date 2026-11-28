"use client";

import { useMemo, useState, useCallback } from "react";
import {
  DateRangeMode,
  DateRangeFields,
  EMPTY_DATE_RANGE_FIELDS,
  computeDateRange,
  todayDateStr,
} from "@/lib/dateRange";

/**
 * Shared state + resolved {start, end} for the Access Logs / Clips date filter.
 * One hook instance per page, both pages render the same <DateRangeFilter />
 * against whatever this returns, so behaviour never drifts between them.
 */
export function useDateRangeFilter(defaultMode: DateRangeMode = "7d") {
  const [mode, setModeRaw] = useState<DateRangeMode>(defaultMode);
  const [fields, setFields] = useState<DateRangeFields>(EMPTY_DATE_RANGE_FIELDS);

  const setMode = useCallback((next: DateRangeMode) => {
    setModeRaw(next);
    // Default the specific-date picker to today the first time it's opened.
    if (next === "date") {
      setFields((prev) => (prev.specificDate ? prev : { ...prev, specificDate: todayDateStr() }));
    }
  }, []);

  const setField = useCallback(<K extends keyof DateRangeFields>(key: K, value: DateRangeFields[K]) => {
    setFields((prev) => ({ ...prev, [key]: value }));
  }, []);

  const range = useMemo(() => computeDateRange(mode, fields), [mode, fields]);

  return { mode, setMode, fields, setField, setFields, range };
}

export type UseDateRangeFilterReturn = ReturnType<typeof useDateRangeFilter>;
