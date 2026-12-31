/**
 * Web Push delivery. Each message is encrypted for one browser's
 * subscription and handed to that browser's push service (FCM for Chrome,
 * Mozilla's for Firefox, WNS for Edge, Apple's for Safari), which wakes the
 * frontend's service worker (frontend/public/sw.js) to show it -- even with
 * the web app's tab closed.
 */
import webpush from "web-push";
import { config } from "./config.js";
import * as db from "./db.js";

export const pushEnabled = Boolean(config.vapidPublicKey && config.vapidPrivateKey);
if (pushEnabled) {
  webpush.setVapidDetails(config.vapidSubject, config.vapidPublicKey, config.vapidPrivateKey);
}

// Only real browser push services -- this server POSTs to whatever endpoint a
// subscription names, so an arbitrary URL here would let anyone point it at
// internal hosts.
const PUSH_HOSTS = [".googleapis.com", ".mozilla.com", ".mozaws.net", ".notify.windows.com", ".push.apple.com"];
const MAX_ENDPOINT = 2048;

/** The normalized endpoint if it is a plain https URL of a browser push
 * service, else null. The hostname may only hold letters, digits, dots and
 * hyphens: web-push connects using the older url.parse, which cuts
 * "127.0.0.1;.googleapis.com" at the ";" and would dial 127.0.0.1. */
export function pushEndpoint(endpoint: unknown): string | null {
  if (typeof endpoint !== "string" || endpoint.length > MAX_ENDPOINT) return null;
  try {
    const url = new URL(endpoint);
    // No explicit port or credentials: a real push endpoint never needs them.
    if (url.protocol !== "https:" || url.port || url.username || url.password) return null;
    if (!/^[a-z0-9.-]+$/.test(url.hostname) || !PUSH_HOSTS.some((h) => url.hostname.endsWith(h))) return null;
    return url.href;
  } catch {
    return null;
  }
}

export interface PushMessage {
  title: string;
  body: string;
  /** Web app path to open on click, e.g. "#/asset/btc". */
  url?: string;
  /** A newer notification with the same tag replaces the older one on screen. */
  tag?: string;
  /** How long the push service keeps trying an offline browser, seconds. */
  ttlSec?: number;
}

/** Returns whether the push service accepted the message. A subscription the
 * push service says is gone (404/410 -- the user revoked permission or the
 * browser rotated it) is deleted, so it isn't retried forever. Only the
 * subscription that was sent to is deleted: a browser that re-subscribed
 * during the send keeps its new one. */
export async function send(device: db.Device, msg: PushMessage): Promise<boolean> {
  if (!pushEnabled) return false;
  // Checked again here: a row stored before this check existed may still name another host.
  if (!pushEndpoint(device.subscription.endpoint)) {
    await db.deleteExpiredDevice(device.deviceId, device.subscription);
    console.warn(`device ${device.deviceId.slice(0, 8)} has an endpoint that is not a push service -- removed`);
    return false;
  }
  try {
    await webpush.sendNotification(
      device.subscription,
      JSON.stringify({ title: msg.title, body: msg.body, url: msg.url ?? "", tag: msg.tag ?? "" }),
      // Bounded, so a push service that never answers cannot stall the sender.
      { TTL: msg.ttlSec ?? 3600, urgency: "high", timeout: 10_000 }
    );
    return true;
  } catch (err) {
    const status = (err as { statusCode?: number }).statusCode;
    if (status === 404 || status === 410) {
      if (await db.deleteExpiredDevice(device.deviceId, device.subscription)) {
        console.log(`push subscription for device ${device.deviceId.slice(0, 8)} expired (${status}) -- removed`);
      }
    } else {
      console.error(`push to device ${device.deviceId.slice(0, 8)} failed`, status ?? err);
    }
    return false;
  }
}

/** Send one message to every device that opted into it. */
export async function broadcast(wants: (d: db.Device) => boolean, msg: PushMessage): Promise<number> {
  if (!pushEnabled) return 0;
  let sent = 0;
  for (const device of await db.listDevices()) {
    if (wants(device) && (await send(device, msg))) sent++;
  }
  return sent;
}
