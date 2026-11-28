"use client";

import { PageSearchBar } from "@/components/PageSearchBar";
import { PageSizeSelect } from "@/components/filters/PageSizeSelect";

/** Search on the left, rows-per-page on the right, always under the filters. */
export function ListToolbar({
  placeholder,
  pageSize,
  onPageSizeChange,
  pageSizeId = "page-size",
}: {
  placeholder?: string;
  pageSize?: string;
  onPageSizeChange?: (value: string) => void;
  pageSizeId?: string;
}) {
  return (
    <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
      <PageSearchBar placeholder={placeholder} className="max-w-md flex-1" />
      {pageSize != null && onPageSizeChange ? (
        <PageSizeSelect
          id={pageSizeId}
          value={pageSize}
          onChange={onPageSizeChange}
          className="sm:ml-auto"
        />
      ) : null}
    </div>
  );
}
