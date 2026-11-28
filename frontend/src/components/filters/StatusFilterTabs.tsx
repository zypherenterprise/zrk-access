"use client";

interface StatusOption<T extends string> {
  value: T;
  label: string;
}

interface StatusFilterTabsProps<T extends string> {
  value: T;
  options: StatusOption<T>[];
  onChange: (value: T) => void;
  disabled?: boolean;
  className?: string;
}

/** Shared pill-tab status filter used by both Access Logs and Clips. */
export function StatusFilterTabs<T extends string>({
  value, options, onChange, disabled, className,
}: StatusFilterTabsProps<T>) {
  return (
    <div className={`flex items-center border border-border rounded-md overflow-x-auto max-w-full shrink-0 ${className ?? ""}`}>
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          onClick={() => onChange(o.value)}
          disabled={disabled}
          className={`px-3 py-2 sm:py-1.5 text-xs font-medium transition-colors whitespace-nowrap shrink-0 disabled:opacity-40 ${
            value === o.value ? "bg-primary text-primary-foreground" : "bg-card text-muted hover:bg-accent"
          }`}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}
