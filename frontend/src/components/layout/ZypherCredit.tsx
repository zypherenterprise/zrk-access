import { cn } from "@/lib/utils";

export const ZYPHER_SITE = "https://zypherenterprise.com";
export const ZYPHER_CREDIT_LABEL = "Zypher Enterprise (Pvt) Ltd";

type ZypherCreditProps = {
  className?: string;
  /** Quieter styling for a narrow strip. */
  compact?: boolean;
};

/** "Developed by …" with a permalink to Zypher. */
export function ZypherCredit({ className, compact }: ZypherCreditProps) {
  return (
    <p className={cn(compact ? "text-[10px] leading-snug" : "text-xs", className)}>
      Developed by{" "}
      <a
        href={ZYPHER_SITE}
        target="_blank"
        rel="noopener noreferrer"
        className="font-medium underline-offset-2 hover:underline"
        style={{ color: "inherit" }}
      >
        {ZYPHER_CREDIT_LABEL}
      </a>
    </p>
  );
}
