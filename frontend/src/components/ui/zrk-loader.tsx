import { cn } from "@/lib/utils";
import { BRAND_MARK } from "@/components/AppLogo";

/** Spinning ring around the ZRK grain mark. `onPrimary` is for black buttons. */
export function ZrkLoader({
  size = 28,
  className,
  onPrimary = false,
}: {
  size?: number;
  className?: string;
  onPrimary?: boolean;
}) {
  const ring = Math.round(size * 1.45);
  const mark = Math.round(size * 0.62);
  return (
    <span
      className={cn("relative inline-flex shrink-0 items-center justify-center", className)}
      style={{ width: ring, height: ring }}
      role="status"
      aria-label="Loading"
    >
      <span
        className={cn(
          "absolute inset-0 rounded-full border-2 animate-spin",
          onPrimary
            ? "border-primary-foreground/25 border-t-primary-foreground"
            : "border-foreground/15 border-t-foreground",
        )}
        style={{ animationDuration: "0.85s" }}
      />
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img
        src={BRAND_MARK}
        alt=""
        width={mark}
        height={mark}
        className="relative z-10 animate-zrk-breathe rounded-sm bg-white object-contain"
        style={{ width: mark, height: mark }}
      />
    </span>
  );
}

/** Centered loader for a page, table, or dialog that is still fetching. */
export function PageLoading({ className }: { className?: string }) {
  return (
    <div className={cn("flex h-40 items-center justify-center", className)}>
      <ZrkLoader size={36} />
    </div>
  );
}
