"use client";

import { useState, useEffect, useRef } from "react";
import { Search } from "lucide-react";
import { Input } from "@/components/ui/input";
import { usePageSearch } from "@/lib/page-search";
import { cn } from "@/lib/utils";

interface PageSearchBarProps {
  placeholder?: string;
  className?: string;
}

/** Inline search bar for pages that host search above their table/list. */
export function PageSearchBar({ placeholder, className }: PageSearchBarProps) {
  const { query, setQuery, placeholder: defaultPlaceholder } = usePageSearch();
  const [localQ, setLocalQ] = useState(query);
  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => { setLocalQ(query); }, [query]);

  function onChange(v: string) {
    setLocalQ(v);
    if (debounceRef.current) clearTimeout(debounceRef.current);
    debounceRef.current = setTimeout(() => setQuery(v), 250);
  }

  return (
    <div className={cn("relative w-full max-w-md", className)}>
      <Search
        size={14}
        strokeWidth={1.5}
        className="absolute left-3 top-1/2 -translate-y-1/2 text-muted pointer-events-none"
      />
      <Input
        value={localQ}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder ?? defaultPlaceholder}
        className="pl-8 h-9 text-sm w-full"
      />
    </div>
  );
}
