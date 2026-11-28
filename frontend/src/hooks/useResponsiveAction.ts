"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";

/** Desktop keeps a dialog. A phone navigates to the matching subpage. */
export function useResponsiveAction() {
  const [isMobile, setIsMobile] = useState(false);
  const router = useRouter();

  useEffect(() => {
    const mq = window.matchMedia("(max-width: 767px)");
    const apply = () => setIsMobile(mq.matches);
    apply();
    mq.addEventListener("change", apply);
    return () => mq.removeEventListener("change", apply);
  }, []);

  function open(path: string, openModal: () => void) {
    if (isMobile) router.push(path);
    else openModal();
  }

  return { isMobile, open };
}
