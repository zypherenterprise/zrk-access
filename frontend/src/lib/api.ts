/**
 * Centralised API configuration.
 *
 * Default is SAME-ORIGIN (empty prefix): the browser calls the same host that
 * served the page (e.g. https://eye.zypherenterprise.com/api/...), and Next.js
 * proxies /api, /video and /ws to the backend server-side (see next.config.mjs
 * `rewrites`). This works both on localhost and behind an HTTPS tunnel with no
 * mixed-content or localhost issues.
 *
 * Only set NEXT_PUBLIC_API_URL if you intentionally want the browser to hit the
 * backend directly (e.g. a separately exposed backend URL). In that case make
 * sure it uses https:// when the site is served over https.
 */
export const API_BASE: string = process.env.NEXT_PUBLIC_API_URL ?? "";

/**
 * Base URL for the live MJPEG video streams specifically.
 *
 * By default streams follow API_BASE (same-origin → proxied by Next.js).
 * The Next proxy adds a hop and some buffering to a long-lived multipart
 * stream, so on LAN deployments where the backend port (8000) is reachable
 * from the browser, set NEXT_PUBLIC_STREAM_URL=http://<host>:8000 at build
 * time to bypass the proxy for video only, lower glass-to-glass latency,
 * and N camera tiles no longer tie up N proxy connections.
 */
export const STREAM_BASE: string = process.env.NEXT_PUBLIC_STREAM_URL ?? API_BASE;
