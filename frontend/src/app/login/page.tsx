"use client";

import { Suspense, useEffect } from "react";
import { useRouter, useSearchParams } from "next/navigation";

/** Old URL. Sign-in lives at /. */
function Go() {
  const router = useRouter();
  const params = useSearchParams();
  useEffect(() => {
    const next = params.get("next");
    router.replace(next ? `/?next=${encodeURIComponent(next)}` : "/");
  }, [router, params]);
  return null;
}

export default function Page() {
  return (
    <Suspense>
      <Go />
    </Suspense>
  );
}
