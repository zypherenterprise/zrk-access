"use client";

import { useEffect } from "react";
import { installCsrfFetchPatch } from "@/lib/live-fetch";

/** Installs the CSRF fetch patch for the whole app (dashboard + monitor). */
export function CsrfBoot() {
  useEffect(() => installCsrfFetchPatch(), []);
  return null;
}
