/**
 * Parser for the QR / barcode sticker on a ZKTeco SpeedFace-V5L.
 *
 * This site only registers SpeedFace-V5L readers. The back label is not a
 * single standard, field units print any of:
 *
 *   1. Bare serial          CECK191260001
 *   2. Key/value pairs      SN:CECK191260001;MAC:00:17:61:AA:BB:CC;IP:192.168.1.201
 *   3. JSON                 {"sn":"CECK191260001","ip":"192.168.1.201"}
 *   4. A support / product URL with ?sn= on the query string
 *
 * The on-screen ZSmart / video-door QR is a different code (app binding, not
 * the device identity). Scanning that must not silently fill a wrong IP/port.
 *
 * Standalone SDK comms (what this backend uses) are always TCP 4370 with a
 * Comm Key. HTTP/ADMS ports (80, 8088, 4371) on a label are ignored.
 */

export const SPEEDFACE_MODEL = "SpeedFace-V5L";
export const ZK_TCP_PORT = 4370;
export const ZK_COMM_KEY_DEFAULT = 0;
/** Factory Ethernet default on SpeedFace-V5L&H5L series. */
export const SPEEDFACE_DEFAULT_IP = "192.168.1.201";

export type ZkScanKind = "label" | "serial" | "wrong_qr" | "unknown";

export interface ScannedZkDevice {
  raw: string;
  serial?: string;
  ip?: string;
  port?: number;
  mac?: string;
  model?: string;
  commKey?: number;
  kind: ZkScanKind;
  /** True when a printed model is present and is not a SpeedFace-V5L variant. */
  unsupportedModel: boolean;
}

const IPV4_RE = /\b(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\b/;
const MAC_RE  = /\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b/;
const URL_RE  = /\b(?:https?):\/\/[^\s;,|]+/i;
/** ZKTeco serials are short alphanumeric tokens, often 9–15 chars. */
const BARE_SN_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{5,31}$/;

type Field = "ip" | "port" | "serial" | "mac" | "model" | "commKey";

const KEY_ALIASES: Record<string, Field> = {
  ip: "ip", ipaddr: "ip", ipaddress: "ip", address: "ip", host: "ip", lan: "ip",
  port: "port", zkport: "port", commport: "port",
  sn: "serial", serial: "serial", serialno: "serial", serialnumber: "serial",
  devicesn: "serial", devid: "serial", deviceid: "serial",
  mac: "mac", macaddr: "mac", macaddress: "mac",
  model: "model", type: "model", product: "model", device: "model",
  commkey: "commKey", comm: "commKey", communicationkey: "commKey",
  devicepassword: "commKey", password: "commKey", pwd: "commKey", key: "commKey",
};

function normaliseKey(key: string): string {
  return key.toLowerCase().replace(/[^a-z0-9]/g, "");
}

function normaliseMac(mac: string): string {
  return mac.replace(/-/g, ":").toUpperCase();
}

/** SpeedFace-V5L, SpeedFace-V5L[TD], SpeedFace V5L [TI], etc. */
export function isSpeedFaceV5L(model: string | undefined): boolean {
  if (!model) return false;
  return /speed\s*face[\s-]*v\s*5\s*l/i.test(model);
}

function looksLikeBindingQr(text: string): boolean {
  const t = text.toLowerCase();
  return (
    t.includes("zsmart")
    || t.includes("/app/v1/adreg")
    || t.includes("videodoor")
    || t.includes("video door")
    || t.includes("connection qr")
    || /cloud.?server/i.test(text)
  );
}

function assign(out: ScannedZkDevice, field: Field, value: string) {
  const v = value.trim().replace(/^["']|["']$/g, "");
  if (!v) return;
  switch (field) {
    case "port": {
      const n = parseInt(v, 10);
      if (Number.isFinite(n) && n > 0 && n < 65536 && out.port === undefined) out.port = n;
      break;
    }
    case "commKey": {
      const n = parseInt(v, 10);
      if (Number.isFinite(n) && n >= 0 && n <= 999999 && out.commKey === undefined) out.commKey = n;
      break;
    }
    case "mac":
      if (!out.mac && MAC_RE.test(v)) out.mac = normaliseMac(v);
      break;
    case "ip":
      if (!out.ip && IPV4_RE.test(v)) out.ip = v.match(IPV4_RE)![0];
      break;
    default:
      if (!out[field]) out[field] = v;
  }
}

function applyUrl(out: ScannedZkDevice, rawUrl: string) {
  const cleaned = rawUrl.replace(/[),;"']+$/, "");
  let url: URL;
  try {
    url = new URL(cleaned);
  } catch {
    return;
  }
  if (IPV4_RE.test(url.hostname)) assign(out, "ip", url.hostname);
  if (url.port) assign(out, "port", url.port);
  url.searchParams.forEach((value, key) => {
    const field = KEY_ALIASES[normaliseKey(key)];
    if (field) assign(out, field, value);
  });
}

function applyObject(out: ScannedZkDevice, obj: unknown) {
  if (!obj || typeof obj !== "object") return;
  for (const [key, value] of Object.entries(obj as Record<string, unknown>)) {
    if (value === null || value === undefined) continue;
    if (typeof value === "object") { applyObject(out, value); continue; }
    const field = KEY_ALIASES[normaliseKey(key)];
    if (field) assign(out, field, String(value));
  }
}

function applyPairs(out: ScannedZkDevice, text: string) {
  for (const segment of text.split(/[;,\n\r|\t]+/)) {
    const m = segment.match(/^\s*([A-Za-z][A-Za-z0-9 _-]{0,24})\s*[:=]\s*(.+?)\s*$/);
    if (!m) continue;
    const field = KEY_ALIASES[normaliseKey(m[1])];
    if (field) assign(out, field, m[2]);
  }
}

/**
 * HTTP / ADMS / video-door ports on a sticker are not the SDK port the
 * backend dials. Keep 4370 unless the label explicitly printed 4370.
 */
export function sdkPortFromScan(port: number | undefined): number {
  return port === ZK_TCP_PORT ? ZK_TCP_PORT : ZK_TCP_PORT;
}

export function parseZkDeviceCode(raw: string): ScannedZkDevice {
  const text = (raw ?? "").trim();
  const out: ScannedZkDevice = {
    raw: text,
    kind: "unknown",
    unsupportedModel: false,
  };
  if (!text) return out;

  if (looksLikeBindingQr(text)) {
    out.kind = "wrong_qr";
    return out;
  }

  let jsonParsed = false;
  if (/^[[{]/.test(text)) {
    try {
      applyObject(out, JSON.parse(text));
      jsonParsed = true;
    } catch {
      /* not JSON */
    }
  }

  let rest = text;
  const urlMatch = text.match(URL_RE);
  if (urlMatch) {
    applyUrl(out, urlMatch[0]);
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
  if (!out.serial && BARE_SN_RE.test(text) && !out.ip && !out.mac) {
    out.serial = text;
  }

  out.unsupportedModel = !!out.model && !isSpeedFaceV5L(out.model);

  if (out.serial && (out.ip || out.mac || out.model)) out.kind = "label";
  else if (out.serial) out.kind = "serial";
  else if (out.ip || out.mac) out.kind = "label";
  else out.kind = "unknown";

  return out;
}

/** Strip a pasted URL / userinfo / trailing path so the IP field stays an IP. */
export function sanitizeZkHost(raw: string): { ip: string; port?: number } {
  let s = (raw ?? "").trim();
  if (!s) return { ip: "" };
  s = s.replace(/^(rtsps?|https?):\/\//i, "");
  const at = s.lastIndexOf("@");
  if (at >= 0) s = s.slice(at + 1);
  s = s.split("/")[0].split("?")[0] ?? s;
  const m = s.match(/^(.+):(\d+)$/);
  if (m) {
    const port = parseInt(m[2], 10);
    return {
      ip: m[1],
      port: Number.isFinite(port) && port > 0 && port < 65536 ? port : undefined,
    };
  }
  return { ip: s };
}

export function describeZkScan(d: ScannedZkDevice): { label: string; value: string }[] {
  const out: { label: string; value: string }[] = [];
  if (d.model)  out.push({ label: "Model",  value: d.model });
  if (d.serial) out.push({ label: "Serial", value: d.serial });
  if (d.ip)     out.push({ label: "LAN IP", value: d.ip });
  if (d.mac)    out.push({ label: "MAC",    value: d.mac });
  if (d.commKey !== undefined) out.push({ label: "Comm Key", value: String(d.commKey) });
  return out;
}
