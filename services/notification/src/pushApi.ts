/** REST API the frontend uses to turn alerts on/off for its browser.
 *
 * A device is identified by a random UUID the browser generates and keeps in
 * localStorage; knowing it is what lets a browser update or delete its own
 * row, so it's treated as a secret and never listed back out. */
import express, { type ErrorRequestHandler, type NextFunction, type Request, type Response, Router } from "express";
import { ECDH } from "node:crypto";
import { config } from "./config.js";
import * as db from "./db.js";
import { pushEnabled, pushEndpoint, send } from "./push.js";

export const pushRouter: Router = express.Router();

const DEVICE_ID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const MAX_HOLDINGS = 20;
const MAX_KEY = 256;

type Parsed<T> = { ok: true; value: T } | { ok: false; error: string };

/** p256dh must be an uncompressed P-256 point (65 bytes, 0x04 prefix) and auth a
 * 16-byte secret, both base64url. Anything else would only fail later, at send time. */
function validWebPushKeys(p256dh: string, auth: string): boolean {
  if (p256dh.length > MAX_KEY || auth.length > MAX_KEY) return false;
  if (!/^[A-Za-z0-9_-]+$/.test(p256dh) || !/^[A-Za-z0-9_-]+$/.test(auth)) return false;
  const point = Buffer.from(p256dh, "base64url");
  if (point.length !== 65 || point[0] !== 0x04 || Buffer.from(auth, "base64url").length !== 16) return false;
  try {
    // Throws if the point is not on the curve.
    ECDH.convertKey(point, "prime256v1");
    return true;
  } catch {
    return false;
  }
}

function parseDevice(body: unknown): Parsed<{ subscription: db.PushSubscriptionJson; holdings: db.PushHolding[]; rules: db.AlertRules }> {
  const b = body as Record<string, unknown> | null;
  const sub = b?.subscription as Partial<db.PushSubscriptionJson> | undefined;
  const endpoint = pushEndpoint(sub?.endpoint);
  if (!endpoint) {
    return { ok: false, error: "subscription.endpoint must be an https URL of a browser push service" };
  }
  if (typeof sub?.keys?.p256dh !== "string" || typeof sub?.keys?.auth !== "string") {
    return { ok: false, error: "subscription.keys.p256dh and .auth are required" };
  }
  if (!validWebPushKeys(sub.keys.p256dh, sub.keys.auth)) {
    return { ok: false, error: "subscription.keys are not valid Web Push keys" };
  }

  const rawHoldings = Array.isArray(b?.holdings) ? (b.holdings as Record<string, unknown>[]) : null;
  if (!rawHoldings || rawHoldings.length > MAX_HOLDINGS) {
    return { ok: false, error: `holdings must be an array of at most ${MAX_HOLDINGS}` };
  }
  const holdings: db.PushHolding[] = [];
  for (const h of rawHoldings) {
    const source = h?.source, qty = h?.qty, avg = h?.avg;
    if (typeof source !== "string" || !/^[a-z0-9_]{1,32}$/.test(source)) return { ok: false, error: "holding.source is invalid" };
    // Number.isFinite: JSON "1e999" parses to Infinity, which passes > 0.
    if (typeof qty !== "number" || !Number.isFinite(qty) || !(qty > 0) || typeof avg !== "number" || !Number.isFinite(avg) || !(avg >= 0)) {
      return { ok: false, error: `holding ${source}: qty must be > 0 and avg >= 0` };
    }
    holdings.push({ source, qty, avg });
  }

  const r = (b?.rules ?? {}) as Record<string, unknown>;
  const pct = (v: unknown, max: number): number | null | undefined =>
    v == null ? null : typeof v === "number" && v > 0 && v <= max ? v : undefined;
  const takeProfitPct = pct(r.takeProfitPct, 1000);
  const stopLossPct = pct(r.stopLossPct, 99);
  if (takeProfitPct === undefined) return { ok: false, error: "rules.takeProfitPct must be between 0 and 1000, or null" };
  if (stopLossPct === undefined) return { ok: false, error: "rules.stopLossPct must be between 0 and 99, or null" };
  const rules: db.AlertRules = {
    takeProfitPct,
    stopLossPct,
    signalChanges: r.signalChanges === true,
    suddenMoves: r.suddenMoves === true,
  };

  return {
    ok: true,
    value: { subscription: { endpoint, keys: { p256dh: sub.keys.p256dh, auth: sub.keys.auth } }, holdings, rules },
  };
}

/** Last middleware in index.ts: turns body-parser and other errors into JSON,
 * so clients never get Express's HTML page with a stack trace and file paths. */
export const pushError: ErrorRequestHandler = (err, _req, res, next) => {
  if (res.headersSent) {
    next(err);
    return;
  }
  if (err.status === 400 || err.status === 413) {
    res.status(err.status).json({ error: "The request body is invalid or too large." });
    return;
  }
  console.error("Push request failed", err);
  res.status(500).json({ error: "The notification service could not complete this request." });
};

function deviceId(req: Request, res: Response): string | null {
  const id = String(req.params.deviceId ?? "").toLowerCase();
  if (!DEVICE_ID_RE.test(id)) {
    res.status(400).json({ error: "device id must be a UUID" });
    return null;
  }
  return id;
}

function requirePush(_req: Request, res: Response, next: NextFunction): void {
  if (!pushEnabled) {
    res.status(503).json({ error: "push alerts are not configured on the server (VAPID keys missing)" });
    return;
  }
  next();
}

pushRouter.use(requirePush);

pushRouter.get("/public-key", (_req, res) => {
  res.json({ publicKey: config.vapidPublicKey });
});

pushRouter.put("/devices/:deviceId", async (req, res, next) => {
  const id = deviceId(req, res);
  if (!id) return;
  const parsed = parseDevice(req.body);
  if (!parsed.ok) {
    res.status(400).json({ error: parsed.error });
    return;
  }
  try {
    await db.upsertDevice(id, parsed.value.subscription, parsed.value.holdings, parsed.value.rules);
    res.json({ ok: true });
  } catch (err) {
    next(err);
  }
});

pushRouter.delete("/devices/:deviceId", async (req, res, next) => {
  const id = deviceId(req, res);
  if (!id) return;
  try {
    res.json({ ok: await db.deleteDevice(id) });
  } catch (err) {
    next(err);
  }
});

pushRouter.post("/devices/:deviceId/test", async (req, res, next) => {
  const id = deviceId(req, res);
  if (!id) return;
  try {
    const device = await db.getDevice(id);
    if (!device) {
      res.status(404).json({ error: "alerts aren't on for this browser" });
      return;
    }
    const ok = await send(device, {
      title: "Alerts are on",
      body: "This is how price alerts will look. You can close the web app -- they still arrive.",
      tag: "test",
      ttlSec: 300,
    });
    res.status(ok ? 200 : 502).json({ ok });
  } catch (err) {
    next(err);
  }
});
