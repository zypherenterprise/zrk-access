/**
 * Shared page-size ("entries per page") options for the paginated admin views.
 *
 * Access Logs and Clips list the same events in two shapes, so their paging
 * controls are kept identical here rather than duplicated per page.
 */

export interface PageSizeOption {
  value: string;
  label: string;
}

export const PAGE_SIZE_OPTIONS: PageSizeOption[] = [
  { value: "15",  label: "15"  },
  { value: "20",  label: "20"  },
  { value: "25",  label: "25"  },
  { value: "30",  label: "30"  },
  { value: "all", label: "All" },
];

/**
 * Hard cap behind the "All" option. "All" is a convenience, not a promise , 
 * every row carries a snapshot thumbnail, so an unbounded request on a busy
 * gate would pull tens of thousands of rows and images.
 */
export const ALL_PAGE_SIZE = 200;

/**
 * Clips are heavier per entry than log rows (each tile is an animated WebP or
 * an MP4 poster), so "All" is capped lower there.
 */
export const ALL_CLIP_PAGE_SIZE = 96;

/** Resolve a select value to the row count to request from the API. */
export function resolvePageSize(option: string, allCap: number = ALL_PAGE_SIZE): number {
  if (option === "all") return allCap;
  const n = parseInt(option, 10);
  return Number.isFinite(n) && n > 0 ? n : 15;
}
