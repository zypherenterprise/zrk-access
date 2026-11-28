/**
 * Detect whether the app is running as an installed PWA (standalone window),
 * as opposed to a normal browser tab.
 *
 * Why this matters: the installed app is meant to be a locked-down gate
 * kiosk, only `/monitor` should ever be reachable from it. A tablet with
 * the icon on its home screen is physically accessible to anyone walking
 * by, so the full admin dashboard (even PIN/session-gated) must not be
 * reachable from that surface. See DashboardShell's standalone guard.
 */
export function isStandalonePwa(): boolean {
  if (typeof window === "undefined") return false;
  const mql = window.matchMedia?.("(display-mode: standalone)").matches;
  // iOS Safari's "Add to Home Screen" doesn't support the display-mode
  // media query, it sets `navigator.standalone` instead.
  const iosStandalone = (window.navigator as unknown as { standalone?: boolean }).standalone === true;
  // Trusted Web Activity (Android) launches via a referrer, not display-mode.
  const androidTwa = document.referrer.startsWith("android-app://");
  return Boolean(mql || iosStandalone || androidTwa);
}
