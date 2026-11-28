/**
 * Parser for the QR / barcode label printed on IP cameras and NVRs.
 *
 * There is no standard for what vendors encode on those labels, so this reads
 * the four shapes that actually turn up in the field rather than assuming one:
 *
 *   1. A full stream URL     rtsp://admin:pass@192.168.1.64:554/Streaming/Channels/101
 *   2. JSON                  {"ip":"192.168.1.64","sn":"DS-2CD...","port":554}
 *   3. Key/value pairs       SN:DS-2CD2143G0;MAC:A4:CF:12:83:5E:2A;IP:192.168.1.64
 *   4. A bare token          DS-2CD2143G0-I20240101AAWR123456789  (just the serial)
 *
 * Anything unrecognised is still handed back as `raw` so the operator can see
 * what was read and copy it manually, a scan never silently does nothing.
 */

export interface ScannedDevice {
  /** Exactly what the scanner read, always present. */
  raw: string;
  rtspUrl?: string;
  ip?: string;
  port?: number;
  username?: string;
  password?: string;
  serial?: string;
  mac?: string;
  model?: string;
  /** No usable field could be extracted. */
  unknown: boolean;
}

const IPV4_RE = /\b(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\b/;
const MAC_RE  = /\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b/;
// Stops at the pair separators, so a URL sitting between two key/value fields
// does not swallow the field that follows it.
const URL_RE  = /\b(?:rtsps?|https?):\/\/[^\s;,|]+/i;

type Field = "ip" | "port" | "serial" | "mac" | "model" | "username" | "password" | "rtspUrl";

/** Vendor labels are inconsistent; map every spelling seen in the wild. */
const KEY_ALIASES: Record<string, Field> = {
  ip: "ip", ipaddr: "ip", ipaddress: "ip", address: "ip", addr: "ip", host: "ip", lan: "ip",
  port: "port", rtspport: "port", mediaport: "port",
  sn: "serial", serial: "serial", serialno: "serial", serialnumber: "serial",
  uuid: "serial", devid: "serial", deviceid: "serial", devicesn: "serial", id: "serial",
  mac: "mac", macaddr: "mac", macaddress: "mac", eth: "mac",
  model: "model", devtype: "model", devicetype: "model", product: "model", dt: "model",
  user: "username", username: "username", usr: "username", account: "username",
  pwd: "password", pass: "password", password: "password", psw: "password",
  url: "rtspUrl", rtsp: "rtspUrl", stream: "rtspUrl",
};

/** `mac_address` / `MAC-ADDR` / `Serial Number` all collapse to one lookup key. */
function normaliseKey(key: string): string {
  return key.toLowerCase().replace(/[^a-z0-9]/g, "");
}

function normaliseMac(mac: string): string {
  return mac.replace(/-/g, ":").toUpperCase();
}

function assign(out: ScannedDevice, field: Field, value: string) {
  const v = value.trim().replace(/^["']|["']$/g, "");
  if (!v) return;
  // First writer wins: an explicit URL or JSON should not be clobbered by a
  // looser pattern match later in the pipeline.
  switch (field) {
    case "port": {
      const n = parseInt(v, 10);
      if (Number.isFinite(n) && n > 0 && n < 65536 && out.port === undefined) out.port = n;
      break;
    }
    case "mac":
      if (!out.mac && MAC_RE.test(v)) out.mac = normaliseMac(v);
      break;
    case "ip":
      if (!out.ip && IPV4_RE.test(v)) out.ip = v.match(IPV4_RE)![0];
      break;
    case "rtspUrl":
      if (!out.rtspUrl && /^rtsps?:\/\//i.test(v)) out.rtspUrl = v;
      break;
    default:
      if (!out[field]) out[field] = v;
  }
}

function applyUrl(out: ScannedDevice, rawUrl: string) {
  // Strip trailing punctuation a label or a wrapping format may have added.
  const cleaned = rawUrl.replace(/[),;"']+$/, "");
  let url: URL;
  try {
    url = new URL(cleaned);
  } catch {
    return;
  }
  const scheme = url.protocol.replace(":", "").toLowerCase();
  if (scheme === "rtsp" || scheme === "rtsps") {
    if (!out.rtspUrl) out.rtspUrl = cleaned;
  }
  // An http(s) QR is usually a device landing page; its hostname is the device
  // only when it is a literal IP (a vendor support URL must not become the IP).
  if (IPV4_RE.test(url.hostname)) assign(out, "ip", url.hostname);
  if (url.port) assign(out, "port", url.port);
  if (url.username) assign(out, "username", decodeURIComponent(url.username));
  if (url.password) assign(out, "password", decodeURIComponent(url.password));
  url.searchParams.forEach((value, key) => {
    const field = KEY_ALIASES[normaliseKey(key)];
    if (field) assign(out, field, value);
  });
}

function applyObject(out: ScannedDevice, obj: unknown) {
  if (!obj || typeof obj !== "object") return;
  for (const [key, value] of Object.entries(obj as Record<string, unknown>)) {
    if (value === null || value === undefined) continue;
    if (typeof value === "object") { applyObject(out, value); continue; }
    const field = KEY_ALIASES[normaliseKey(key)];
    if (field) assign(out, field, String(value));
  }
}

function applyPairs(out: ScannedDevice, text: string) {
  for (const segment of text.split(/[;,\n\r|\t]+/)) {
    // Split on the FIRST separator only, a MAC value contains colons too.
    const m = segment.match(/^\s*([A-Za-z][A-Za-z0-9 _-]{0,20})\s*[:=]\s*(.+?)\s*$/);
    if (!m) continue;
    const field = KEY_ALIASES[normaliseKey(m[1])];
    if (field) assign(out, field, m[2]);
  }
}

export function parseDeviceCode(raw: string): ScannedDevice {
  const text = (raw ?? "").trim();
  const out: ScannedDevice = { raw: text, unknown: true };
  if (!text) return out;

  let jsonParsed = false;
  if (/^[[{]/.test(text)) {
    try {
      applyObject(out, JSON.parse(text));
      jsonParsed = true;
    } catch {
      /* not JSON after all, fall through to the other strategies */
    }
  }

  // Pull any URL out first, then scan the remainder for pairs, so the URL's own
  // "rtsp://…" does not get misread as a `rtsp:` key/value pair.
  let rest = text;
  const urlMatch = text.match(URL_RE);
  if (urlMatch) {
    applyUrl(out, urlMatch[0]);
    // Leave a separator behind so the URL's old slot ends cleanly as a segment.
    rest = text.replace(urlMatch[0], ";");
  }

  if (!jsonParsed) applyPairs(out, rest);

  if (!out.mac) {
    const m = rest.match(MAC_RE);
    if (m) out.mac = normaliseMac(m[0]);
  }
  if (!out.ip) {
    const m = rest.match(IPV4_RE);
    if (m) out.ip = m[0];
  }
  // A label with nothing but an opaque token is almost always the serial.
  if (!out.serial && !out.rtspUrl && !out.ip && !out.mac && /^[A-Za-z0-9][A-Za-z0-9._/-]{5,}$/.test(text)) {
    out.serial = text;
  }

  out.unknown = !out.rtspUrl && !out.ip && !out.serial && !out.mac && !out.model;
  return out;
}

/**
 * Best stream URL we can offer for a scan.
 *
 * When the label carried a real URL we use it verbatim. When it only gave an
 * IP we assemble the host part and stop: the path is vendor-specific
 * (`/Streaming/Channels/101` on Hikvision, `/cam/realmonitor?…` on Dahua) and
 * guessing it would hand the operator a URL that looks complete and fails.
 * `rtspNeedsPath()` tells the UI to say so.
 */
export function buildRtspUrl(d: ScannedDevice): string | null {
  if (d.rtspUrl) return d.rtspUrl;
  if (!d.ip) return null;
  const cred = d.username
    ? `${encodeURIComponent(d.username)}${d.password ? `:${encodeURIComponent(d.password)}` : ""}@`
    : "";
  return `rtsp://${cred}${d.ip}:${d.port ?? 554}/`;
}

export function rtspNeedsPath(d: ScannedDevice): boolean {
  return !d.rtspUrl && !!d.ip;
}

/** Stable device identifier: prefer the printed serial, fall back to the MAC. */
export function deviceIdFor(d: ScannedDevice): string | null {
  return d.serial || d.mac || null;
}

/** Human-readable breakdown of a scan, for the confirmation panel. */
export function describeScan(d: ScannedDevice): { label: string; value: string }[] {
  const out: { label: string; value: string }[] = [];
  if (d.model)    out.push({ label: "Model",    value: d.model });
  if (d.ip)       out.push({ label: "IP address", value: d.port ? `${d.ip}:${d.port}` : d.ip });
  if (d.serial)   out.push({ label: "Serial",   value: d.serial });
  if (d.mac)      out.push({ label: "MAC",      value: d.mac });
  if (d.username) out.push({ label: "Username", value: d.username });
  if (d.rtspUrl)  out.push({ label: "Stream URL", value: d.rtspUrl });
  return out;
}
