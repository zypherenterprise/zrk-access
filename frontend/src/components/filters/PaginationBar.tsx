"use client";

import { Button } from "@/components/ui/button";

interface PaginationBarProps {
  page: number;
  totalPages: number;
  onPageChange: (page: number) => void;
  /** e.g. "Showing 1–15 of 340", left-aligned, next to the nav buttons. */
  summary: string;
  className?: string;
}

/**
 * Shared table/grid pagination bar for Access Logs and Clips.
 *
 * Rendered twice per page, once above the rows (reachable without
 * scrolling past a full page first, right next to the filter/page-size
 * controls it's a natural follow-on from) and once below (so paging
 * forward doesn't require scrolling back up after reading the last row).
 * Both instances share the same `page`/`totalPages` state, so they always
 * agree.
 */
export function PaginationBar({ page, totalPages, onPageChange, summary, className }: PaginationBarProps) {
  return (
    <div className={`flex items-center justify-between gap-3 flex-wrap ${className ?? ""}`}>
      <p className="text-xs text-muted">{summary}</p>
      {totalPages > 1 && (
        <div className="flex items-center gap-1 flex-wrap shrink-0">
          <Button variant="outline" size="sm" className="h-7 text-xs" disabled={page === 0} onClick={() => onPageChange(0)}>««</Button>
          <Button variant="outline" size="sm" className="h-7 text-xs" disabled={page === 0} onClick={() => onPageChange(page - 1)}>‹ Prev</Button>
          <Button variant="outline" size="sm" className="h-7 text-xs" disabled={page >= totalPages - 1} onClick={() => onPageChange(page + 1)}>Next ›</Button>
          <Button variant="outline" size="sm" className="h-7 text-xs" disabled={page >= totalPages - 1} onClick={() => onPageChange(totalPages - 1)}>»»</Button>
        </div>
      )}
    </div>
  );
}
