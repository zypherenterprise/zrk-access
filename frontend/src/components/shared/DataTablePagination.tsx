"use client";

import { Button } from "@/components/ui/button";

export function DataTablePagination({
  currentPage,
  totalItems,
  pageSize,
  onPageChange,
}: {
  currentPage: number;
  totalItems: number;
  pageSize: number;
  onPageChange: (page: number) => void;
}) {
  const totalPages = Math.max(1, Math.ceil(totalItems / pageSize) || 1);
  const start = totalItems === 0 ? 0 : (currentPage - 1) * pageSize + 1;
  const end = Math.min(currentPage * pageSize, totalItems);
  const pages = Array.from({ length: totalPages }, (_, i) => i + 1).filter(
    (page) => page === 1 || page === totalPages || Math.abs(page - currentPage) <= 1,
  );

  return (
    <div className="flex flex-col gap-3 border-t border-border px-4 py-3 sm:flex-row sm:items-center sm:justify-between">
      <p className="text-sm text-muted">
        <span className="font-medium text-foreground">{start}-{end}</span>
        {" of "}
        <span className="font-medium text-foreground">{totalItems}</span>
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="outline" size="sm" disabled={currentPage <= 1} onClick={() => onPageChange(currentPage - 1)}>
          Prev
        </Button>
        {pages.map((page, index) => {
          const prev = pages[index - 1];
          return (
            <span key={page} className="hidden sm:inline-flex items-center gap-1">
              {prev && page - prev > 1 ? <span className="px-1 text-muted">…</span> : null}
              <Button
                variant={page === currentPage ? "default" : "outline"}
                size="sm"
                className="min-w-8"
                onClick={() => onPageChange(page)}
              >
                {page}
              </Button>
            </span>
          );
        })}
        <span className="text-xs text-muted sm:hidden">
          {currentPage} / {totalPages}
        </span>
        <Button
          variant="outline"
          size="sm"
          disabled={currentPage >= totalPages}
          onClick={() => onPageChange(currentPage + 1)}
        >
          Next
        </Button>
      </div>
    </div>
  );
}
