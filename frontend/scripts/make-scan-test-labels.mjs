/**
 * Generates fake camera-label QR codes for testing the Add Camera scanner,
 * and round-trip decodes each one to prove the decode path works.
 *
 * Why this exists: you cannot test the scanner without a physical IP camera
 * label to point a webcam at. This produces the labels — display them on a
 * phone/second screen (or print them) and scan those instead.
 *
 *   node scripts/make-scan-test-labels.mjs
 *
 * Output: public/dev/scan-test/*.png + index.html
 * View at: http://localhost:3000/dev/scan-test/index.html
 *
 * PNG encoding is done by hand (zlib is in Node core) rather than pulling in
 * an image library for a dev-only script.
 */

import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { deflateSync } from "node:zlib";

import {
  MultiFormatWriter, MultiFormatReader, BarcodeFormat, EncodeHintType, DecodeHintType,
  RGBLuminanceSource, BinaryBitmap, HybridBinarizer,
} from "@zxing/library";

const OUT_DIR = join(dirname(fileURLToPath(import.meta.url)), "..", "public", "dev", "scan-test");
// ZXing renders the matrix straight to this pixel size (integer module scaling,
// centred), so no manual upscaling is needed. 480 px is comfortably scannable
// off a phone screen or a printed page.
const IMAGE_PX = 480;

/** The label shapes the parser supports (see src/lib/cameraCode.ts). */
const LABELS = [
  {
    file: "01-full-rtsp-url.png",
    title: "Full RTSP URL (best case)",
    note: "Fills Stream URL verbatim + Device ID from the host. Nothing left to complete.",
    payload: "rtsp://admin:Passw0rd@192.168.1.64:554/Streaming/Channels/101",
  },
  {
    file: "02-json-payload.png",
    title: "JSON payload (Hikvision-style)",
    note: "Fills Device ID from the serial and builds the stream host from the IP.",
    payload: '{"ip":"192.168.1.64","sn":"DS-2CD2143G0-I20240101AAWR123","port":554,"model":"DS-2CD2143G0-I","mac":"a4-cf-12-83-5e-2a"}',
  },
  {
    file: "03-key-value.png",
    title: "Key/value label",
    note: "Semicolon-separated fields; the MAC's colons survive intact.",
    payload: "SN:DS-2CD2143G0-I20240101AAWR123;MAC:A4:CF:12:83:5E:2A;IP:192.168.1.108",
  },
  {
    file: "04-bare-serial.png",
    title: "Bare serial only",
    note: "Fills Device ID. No network info on the label, so Stream URL stays blank.",
    payload: "DS-2CD2143G0-I20200101AAWR123456789",
  },
  {
    file: "05-vendor-support-link.png",
    title: "Vendor support link (Dahua-style)",
    note: "The hostname is ignored (it is not the device) but ?sn= and &dt= are read.",
    payload: "https://www.dahuasecurity.com/support?sn=5J07ABC123456&dt=IPC-HDW2431T",
  },
  {
    file: "06-unreadable.png",
    title: "Marketing text (negative test)",
    note: "Nothing useful in it — the panel should say so and show the raw value.",
    payload: "Thank you for choosing our product!",
  },
];

/** SpeedFace-V5L back-sticker shapes (see src/lib/zkDeviceCode.ts). */
const ZK_LABELS = [
  {
    file: "zk-01-bare-serial.png",
    title: "Bare serial (most SpeedFace stickers)",
    note: "Fills Serial. Type the LAN IP, or use Find on network.",
    payload: "CECK191260001",
  },
  {
    file: "zk-02-key-value.png",
    title: "SN + MAC + IP",
    note: "Fills Serial and LAN IP. Port stays 4370.",
    payload: "SN:CECK191260001;MAC:00:17:61:AA:BB:CC;IP:192.168.1.201",
  },
  {
    file: "zk-03-json.png",
    title: "JSON payload",
    note: "Fills Serial, IP, and Comm Key.",
    payload: '{"sn":"CECK191260001","ip":"192.168.1.201","model":"SpeedFace-V5L","commKey":0}',
  },
  {
    file: "zk-04-wrong-app-qr.png",
    title: "ZSmart / on-screen QR (negative)",
    note: "Must NOT fill the form — tell the operator to scan the back sticker.",
    payload: "https://example.local/app/v1/adreg?sn=CECK191260001",
  },
];

/* ── Minimal grayscale PNG encoder ──────────────────────────────────────── */

const CRC_TABLE = (() => {
  const t = new Int32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    t[n] = c;
  }
  return t;
})();

function crc32(buf) {
  let c = 0xffffffff;
  for (const b of buf) c = CRC_TABLE[(c ^ b) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

function chunk(type, data) {
  const len = Buffer.alloc(4);
  len.writeUInt32BE(data.length);
  const body = Buffer.concat([Buffer.from(type, "ascii"), data]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(body));
  return Buffer.concat([len, body, crc]);
}

/** `gray` is one byte per pixel, row-major. */
function grayscalePng(gray, width, height) {
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr[8] = 8;  // bit depth
  ihdr[9] = 0;  // colour type: grayscale
  // 10..12 = compression, filter, interlace — all 0

  const raw = Buffer.alloc((width + 1) * height);
  for (let y = 0; y < height; y++) {
    raw[y * (width + 1)] = 0; // filter: none
    gray.copy
      ? gray.copy(raw, y * (width + 1) + 1, y * width, (y + 1) * width)
      : Buffer.from(gray.subarray(y * width, (y + 1) * width)).copy(raw, y * (width + 1) + 1);
  }

  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk("IHDR", ihdr),
    chunk("IDAT", deflateSync(raw, { level: 9 })),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}

/* ── Encode / decode ────────────────────────────────────────────────────── */

function encodeQr(text) {
  const hints = new Map();
  hints.set(EncodeHintType.MARGIN, 2);
  hints.set(EncodeHintType.CHARACTER_SET, "UTF-8");
  const matrix = new MultiFormatWriter().encode(text, BarcodeFormat.QR_CODE, IMAGE_PX, IMAGE_PX, hints);

  const width = matrix.getWidth();
  const height = matrix.getHeight();
  const gray = Buffer.alloc(width * height, 255);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      if (matrix.get(x, y)) gray[y * width + x] = 0;
    }
  }
  return { gray, width, height };
}

function decodeGray(gray, width, height) {
  // RGBLuminanceSource wants 32-bit ARGB ints, one per pixel.
  const argb = new Int32Array(width * height);
  for (let i = 0; i < argb.length; i++) {
    const v = gray[i];
    argb[i] = (0xff << 24) | (v << 16) | (v << 8) | v;
  }
  const source = new RGBLuminanceSource(argb, width, height);
  const bitmap = new BinaryBitmap(new HybridBinarizer(source));
  const hints = new Map();
  hints.set(DecodeHintType.POSSIBLE_FORMATS, [BarcodeFormat.QR_CODE]);
  hints.set(DecodeHintType.TRY_HARDER, true);
  return new MultiFormatReader().decode(bitmap, hints).getText();
}

/* ── Run ────────────────────────────────────────────────────────────────── */

mkdirSync(OUT_DIR, { recursive: true });

let failures = 0;
for (const label of [...LABELS, ...ZK_LABELS]) {
  const { gray, width, height } = encodeQr(label.payload);
  writeFileSync(join(OUT_DIR, label.file), grayscalePng(gray, width, height));

  let verdict;
  try {
    const decoded = decodeGray(gray, width, height);
    verdict = decoded === label.payload ? "round-trip OK" : `MISMATCH -> ${decoded}`;
    if (decoded !== label.payload) failures++;
  } catch (e) {
    verdict = `DECODE FAILED (${e?.message ?? e})`;
    failures++;
  }
  console.log(`${label.file.padEnd(28)} ${String(width).padStart(4)}x${height}  ${verdict}`);
}

const html = `<!doctype html>
<meta charset="utf-8">
<title>Scan test labels - ZRK Access</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  body { font: 14px/1.5 system-ui, sans-serif; margin: 0; padding: 24px; background: #f6f7f9; color: #111; }
  h1 { font-size: 18px; margin: 0 0 4px; }
  p.lead { color: #555; margin: 0 0 24px; max-width: 60ch; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: 16px; }
  .card { background: #fff; border: 1px solid #e3e5e8; border-radius: 8px; padding: 16px; }
  .card h2 { font-size: 14px; margin: 0 0 4px; }
  .card p { font-size: 12px; color: #555; margin: 0 0 12px; }
  .card img { width: 100%; max-width: 240px; image-rendering: pixelated; display: block; margin: 0 auto 12px; }
  code { display: block; font-size: 11px; background: #f2f3f5; border-radius: 4px; padding: 8px; word-break: break-all; }
</style>
<h1>Camera label test codes</h1>
<p class="lead">
  Fake camera labels for testing Cameras &rarr; Add Camera &rarr; Scan device code.
  Open this page on a phone or a second screen and hold it up to the webcam,
  or print it. Each card shows what the scanner should do with it.
</p>
<div class="grid">
${LABELS.map((l) => `  <div class="card">
    <h2>${l.title}</h2>
    <p>${l.note}</p>
    <img src="${l.file}" alt="${l.title}">
    <code>${l.payload.replace(/&/g, "&amp;").replace(/</g, "&lt;")}</code>
  </div>`).join("\n")}
</div>
<h1 style="margin-top:32px">SpeedFace-V5L sticker test codes</h1>
<p class="lead">
  Fake back-of-device labels for testing HRM &rarr; SpeedFace &rarr; Add Device &rarr; Scan device.
</p>
<div class="grid">
${ZK_LABELS.map((l) => `  <div class="card">
    <h2>${l.title}</h2>
    <p>${l.note}</p>
    <img src="${l.file}" alt="${l.title}">
    <code>${l.payload.replace(/&/g, "&amp;").replace(/</g, "&lt;")}</code>
  </div>`).join("\n")}
</div>
`;
writeFileSync(join(OUT_DIR, "index.html"), html);

console.log(`\n${LABELS.length + ZK_LABELS.length} labels written to public/dev/scan-test/`);
console.log(failures === 0 ? "All round-trip decodes passed." : `${failures} FAILURES`);
process.exit(failures === 0 ? 0 : 1);
