import crypto from "node:crypto";
import zlib from "node:zlib";

const SALT = "vision-session";
const MAX_AGE_SECS = 30 * 24 * 3600;

function bytesToInt(buf) {
  const padded = Buffer.alloc(8);
  buf.copy(padded, 8 - buf.length);
  return Number(padded.readBigUInt64BE(0));
}

function intToBytes(num) {
  const buf = Buffer.alloc(8);
  buf.writeBigUInt64BE(BigInt(num));
  let i = 0;
  while (i < buf.length - 1 && buf[i] === 0) i += 1;
  return buf.subarray(i);
}

function dumpPayload(obj) {
  const json = Buffer.from(JSON.stringify(obj));
  const compressed = zlib.deflateSync(json);
  if (compressed.length < json.length - 1) return `.${compressed.toString("base64url")}`;
  return json.toString("base64url");
}

/**
 * Sign a payload the same way backend/auth.py URLSafeTimedSerializer does.
 * Python still accepts these cookies on the camera service.
 */
export function signSession(payload, secret, nowSecs = Math.floor(Date.now() / 1000)) {
  const body = dumpPayload(payload);
  const stamp = intToBytes(nowSecs).toString("base64url");
  const signed = `${body}.${stamp}`;
  const key = crypto
    .createHash("sha1")
    .update(Buffer.concat([Buffer.from(SALT), Buffer.from("signer"), Buffer.from(secret)]))
    .digest();
  const sig = crypto.createHmac("sha1", key).update(signed).digest().toString("base64url");
  return `${signed}.${sig}`;
}

/** Verify an itsdangerous URLSafeTimedSerializer token (django-concat, HMAC-SHA1). */
export function readSignedSession(token, secret) {
  const parts = String(token).split(".");
  if (parts.length < 3) return null;
  const sig = parts.pop();
  const stamp = parts.pop();
  const payload = parts.join(".");
  const signed = `${payload}.${stamp}`;
  const key = crypto
    .createHash("sha1")
    .update(Buffer.concat([Buffer.from(SALT), Buffer.from("signer"), Buffer.from(secret)]))
    .digest();
  const expected = crypto.createHmac("sha1", key).update(signed).digest();
  let got;
  try {
    got = Buffer.from(sig, "base64url");
  } catch {
    return null;
  }
  if (got.length !== expected.length || !crypto.timingSafeEqual(got, expected)) return null;
  let issued;
  try {
    issued = bytesToInt(Buffer.from(stamp, "base64url"));
  } catch {
    return null;
  }
  const now = Math.floor(Date.now() / 1000);
  if (now - issued > MAX_AGE_SECS) return null;
  try {
    let raw = Buffer.from(payload.startsWith(".") ? payload.slice(1) : payload, "base64url");
    if (payload.startsWith(".")) raw = zlib.inflateSync(raw);
    const data = JSON.parse(raw.toString("utf8"));
    if (!data || data.authenticated !== true) return null;
    return data;
  } catch {
    return null;
  }
}
