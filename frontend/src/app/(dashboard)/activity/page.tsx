"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { Suspense } from "react";
import AccessLogsPage from "../access-logs/page";
import AlertsPage from "../alerts/page";

function ActivityInner() {
  const router = useRouter();
  const params = useSearchParams();
  const tab = params.get("tab") === "alerts" ? "alerts" : "logs";

  return (
    <div className="space-y-4">
      <div className="flex gap-1 border-b border-border">
        {([
          ["logs", "Access Logs"],
          ["alerts", "Alerts"],
        ] as const).map(([id, label]) => (
          <button
            key={id}
            type="button"
            onClick={() => router.replace(id === "logs" ? "/activity" : "/activity?tab=alerts")}
            className={`px-3 py-2 text-sm font-medium border-b-2 -mb-px ${
              tab === id
                ? "border-primary text-foreground"
                : "border-transparent text-muted hover:text-foreground"
            }`}
          >
            {label}
          </button>
        ))}
      </div>
      {tab === "alerts" ? <AlertsPage /> : <AccessLogsPage />}
    </div>
  );
}

export default function ActivityPage() {
  return (
    <Suspense>
      <ActivityInner />
    </Suspense>
  );
}
