"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";

/** Old URL. Zones live at /settings/zones. */
export default function Page() {
  const router = useRouter();
  useEffect(() => {
    router.replace("/settings/zones");
  }, [router]);
  return null;
}
