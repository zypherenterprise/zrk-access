"use client";

import { AreaChart, Area, ResponsiveContainer } from "recharts";
import { type LucideIcon } from "lucide-react";
import { cn } from "@/lib/utils";

interface SparkPoint { v: number }

interface StatCardProps {
  title: string;
  value: string | number;
  icon: LucideIcon;
  iconColor?: string;
  iconBg?: string;
  trend?: SparkPoint[];
  delta?: string;
  deltaPositive?: boolean;
  className?: string;
}

export function StatCard({
  title,
  value,
  icon: Icon,
  iconColor = "text-primary",
  iconBg = "bg-primary-light",
  trend,
  delta,
  deltaPositive = true,
  className,
}: StatCardProps) {
  return (
    <div className={cn("bg-card rounded-lg border border-border shadow-card p-4 sm:p-5 flex flex-col gap-3", className)}>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="text-[10px] sm:text-xs text-muted font-medium uppercase tracking-wide">{title}</p>
          <p className="text-xl sm:text-2xl font-semibold text-foreground mt-1 leading-none">{value}</p>
          {delta && (
            <p className={cn("text-xs mt-1.5", deltaPositive ? "text-success" : "text-destructive")}>
              {delta}
            </p>
          )}
        </div>
        <div className={cn("w-9 h-9 rounded-md flex items-center justify-center shrink-0", iconBg)}>
          <Icon size={17} strokeWidth={1.5} className={iconColor} />
        </div>
      </div>

      {trend && trend.length > 1 && (
        <div className="h-10 -mx-1 text-primary">
          <ResponsiveContainer width="100%" height="100%">
            <AreaChart data={trend} margin={{ top: 2, right: 4, left: 4, bottom: 2 }}>
              <defs>
                <linearGradient id={`grad-${title.replace(/\s/g, "")}`} x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%"   stopColor="currentColor" stopOpacity={0.18} />
                  <stop offset="100%" stopColor="currentColor" stopOpacity={0} />
                </linearGradient>
              </defs>
              <Area
                type="monotone"
                dataKey="v"
                stroke="currentColor"
                strokeWidth={1.5}
                fill={`url(#grad-${title.replace(/\s/g, "")})`}
                dot={false}
                isAnimationActive={false}
              />
            </AreaChart>
          </ResponsiveContainer>
        </div>
      )}
    </div>
  );
}
