import assert from "node:assert/strict";
import { createECDH, randomBytes, randomUUID } from "node:crypto";
import { once } from "node:events";
import http from "node:http";
import https from "node:https";
import { createRequire } from "node:module";
import { test } from "node:test";
import express from "express";
import webpush from "web-push";

// Keys are generated for this run only and never printed.
const vapid = webpush.generateVAPIDKeys();
process.env.VAPID_PUBLIC_KEY = vapid.publicKey;
process.env.VAPID_PRIVATE_KEY = vapid.privateKey;
process.env.VAPID_SUBJECT = "mailto:tests@example.test";
process.env.DATABASE_URL = "";
process.env.NOTIFICATION_DB_PATH = ":memory:";
process.env.ACCOUNT_ORIGIN = "http://localhost:5173";

const { pushError, pushRouter } = await import("../dist/pushApi.js");
const db = await import("../dist/db.js");

// web-push's own copy of http_ece, the decryptor for its aes128gcm payloads.
const requireFromTests = createRequire(import.meta.url);
const ece = createRequire(requireFromTests.resolve("web-push"))("http_ece");

const rules = { takeProfitPct: null, stopLossPct: null, signalChanges: true, suddenMoves: false };
const holdings = [{ source: "btc", qty: 0.5, avg: 1_500_000_000 }];
const close = (server) => new Promise((resolve) => {
  server.closeAllConnections();
  server.close(resolve);
});

function subscriptionFor(endpoint = `https://fcm.googleapis.com/send/${randomUUID()}`) {
  const ecdh = createECDH("prime256v1");
  ecdh.generateKeys();
  const auth = randomBytes(16);
  return {
    ecdh,
    auth,
    json: {
      endpoint,
      keys: { p256dh: ecdh.getPublicKey().toString("base64url"), auth: auth.toString("base64url") },
    },
  };
}

// Starts the app (mirroring index.ts), a fake push service, and a patch that
// sends web-push's https requests to the fake one. Restored in t.after.
async function setup(t) {
  const requests = [];
  const sentOptions = [];
  let answer = async () => 201;

  const fakePush = http.createServer(async (req, res) => {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const entry = { path: req.url, body: Buffer.concat(chunks) };
    requests.push(entry);
    res.writeHead(await answer(entry)).end();
  });
  fakePush.listen(0, "127.0.0.1");
  await once(fakePush, "listening");

  const realRequest = https.request;
  https.request = (options, callback) => {
    sentOptions.push(options);
    return http.request(
      {
        hostname: "127.0.0.1",
        port: fakePush.address().port,
        method: options.method,
        path: options.path,
        headers: options.headers,
        timeout: options.timeout,
      },
      callback
    );
  };

  const app = express();
  app.use(express.json());
  app.use("/push", pushRouter);
  app.use(pushError);
  const server = http.createServer(app);
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const base = `http://127.0.0.1:${server.address().port}/push`;

  t.after(async () => {
    https.request = realRequest;
    await Promise.all([close(server), close(fakePush)]);
  });

  async function call(method, path, body) {
    const response = await fetch(base + path, {
      method,
      headers: body === undefined ? {} : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : typeof body === "string" ? body : JSON.stringify(body),
    });
    return { status: response.status, headers: response.headers, text: await response.text() };
  }

  const put = (id, subscription, overrides = {}) =>
    call("PUT", `/devices/${id}`, { subscription, holdings, rules, ...overrides });

  return {
    requests,
    sentOptions,
    setAnswer: (fn) => {
      answer = fn;
    },
    call,
    put,
  };
}

test("subscribe, then a test send is delivered encrypted with a 10 s timeout", async (t) => {
  const s = await setup(t);
  const id = randomUUID();
  const sub = subscriptionFor();
  assert.equal((await s.put(id, sub.json)).status, 200);

  const sent = await s.call("POST", `/devices/${id}/test`);
  assert.equal(sent.status, 200);
  assert.deepEqual(JSON.parse(sent.text), { ok: true });

  assert.equal(s.requests.length, 1);
  assert.equal(s.sentOptions.at(-1).timeout, 10_000);
  const plain = ece.decrypt(s.requests[0].body, {
    version: "aes128gcm",
    privateKey: sub.ecdh,
    authSecret: sub.auth.toString("base64url"),
  });
  assert.equal(JSON.parse(plain.toString()).title, "Alerts are on");
});

test("unsubscribing turns the test send into a 404", async (t) => {
  const s = await setup(t);
  const id = randomUUID();
  assert.equal((await s.put(id, subscriptionFor().json)).status, 200);
  assert.deepEqual(JSON.parse((await s.call("DELETE", `/devices/${id}`)).text), { ok: true });
  assert.equal((await s.call("POST", `/devices/${id}/test`)).status, 404);
  assert.equal(s.requests.length, 0);
});

for (const status of [404, 410]) {
  test(`a ${status} from the push service removes the device`, async (t) => {
    const s = await setup(t);
    const id = randomUUID();
    assert.equal((await s.put(id, subscriptionFor().json)).status, 200);
    s.setAnswer(async () => status);

    assert.equal((await s.call("POST", `/devices/${id}/test`)).status, 502);
    assert.equal((await s.call("POST", `/devices/${id}/test`)).status, 404);
    assert.equal(s.requests.length, 1);
  });
}

test("a 500 from the push service keeps the device", async (t) => {
  const s = await setup(t);
  const id = randomUUID();
  assert.equal((await s.put(id, subscriptionFor().json)).status, 200);
  s.setAnswer(async () => 500);

  assert.equal((await s.call("POST", `/devices/${id}/test`)).status, 502);
  assert.equal((await s.call("POST", `/devices/${id}/test`)).status, 502);
  assert.equal(s.requests.length, 2);
  assert.ok(await db.getDevice(id));
});

test("re-subscribing during a send that ends in 410 keeps the new subscription", async (t) => {
  const s = await setup(t);
  const id = randomUUID();
  const first = subscriptionFor();
  const second = subscriptionFor();
  assert.equal((await s.put(id, first.json)).status, 200);

  let arrived;
  let release;
  const reached = new Promise((resolve) => {
    arrived = resolve;
  });
  const gate = new Promise((resolve) => {
    release = resolve;
  });
  s.setAnswer(async () => {
    arrived();
    await gate;
    return 410;
  });

  const pending = s.call("POST", `/devices/${id}/test`);
  await reached;
  assert.equal((await s.put(id, second.json)).status, 200);
  release();
  assert.equal((await pending).status, 502);

  assert.equal((await db.getDevice(id)).subscription.endpoint, second.json.endpoint);
  s.setAnswer(async () => 201);
  assert.equal((await s.call("POST", `/devices/${id}/test`)).status, 200);
  assert.equal(s.requests.at(-1).path, new URL(second.json.endpoint).pathname);
});

test("two simultaneous first saves of one device both succeed", async () => {
  const id = randomUUID();
  const a = subscriptionFor();
  const b = subscriptionFor();
  await Promise.all([
    db.upsertDevice(id, a.json, holdings, rules),
    db.upsertDevice(id, b.json, holdings, rules),
  ]);
  assert.ok(await db.getDevice(id));
});

test("alert memory survives a subscription change but resets when rules change", async (t) => {
  const s = await setup(t);
  const id = randomUUID();
  assert.equal((await s.put(id, subscriptionFor().json)).status, 200);
  await db.saveDeviceState(id, { "tp:btc": true });

  const moved = subscriptionFor();
  assert.equal((await s.put(id, moved.json)).status, 200);
  const kept = await db.getDevice(id);
  assert.deepEqual(kept.state, { "tp:btc": true });
  assert.equal(kept.subscription.endpoint, moved.json.endpoint);

  assert.equal((await s.put(id, moved.json, { rules: { ...rules, takeProfitPct: 20 } })).status, 200);
  assert.deepEqual((await db.getDevice(id)).state, {});
});

test("endpoints that are not plain https browser push URLs are refused", async (t) => {
  const s = await setup(t);
  const rejected = [
    "http://fcm.googleapis.com/x",
    "https://127.0.0.1/x",
    "https://169.254.169.254/x",
    "https://market-data:8001/x",
    "https://fcm.googleapis.com@127.0.0.1/x",
    "https://fcm.googleapis.com.evil.example/x",
    "https://fcm.googleapis.com:8001/x",
    "https://user:pw@fcm.googleapis.com/x",
    // new URL() and web-push's url.parse() disagree about where these hosts end.
    ...[";", "'", '"', "`", "{", "}"].map((c) => `https://127.0.0.1${c}.googleapis.com/x`),
    `https://fcm.googleapis.com/${"a".repeat(2048)}`,
  ];
  for (const endpoint of rejected) {
    const res = await s.put(randomUUID(), subscriptionFor(endpoint).json);
    assert.equal(res.status, 400, endpoint);
    assert.deepEqual(
      JSON.parse(res.text),
      { error: "subscription.endpoint must be an https URL of a browser push service" },
      endpoint
    );
  }
});

test("a stored endpoint that is not a push service is dropped, not contacted", async (t) => {
  const s = await setup(t);
  const id = randomUUID();
  await db.upsertDevice(id, subscriptionFor("https://127.0.0.1;.googleapis.com/x").json, holdings, rules);
  assert.equal((await s.call("POST", `/devices/${id}/test`)).status, 502);
  assert.equal(s.requests.length, 0);
  assert.equal(await db.getDevice(id), undefined);
});

test("the four browser push services are accepted", async (t) => {
  const s = await setup(t);
  for (const host of [
    "fcm.googleapis.com",
    "updates.push.services.mozilla.com",
    "wns2-pn1p.notify.windows.com",
    "web.push.apple.com",
  ]) {
    const res = await s.put(randomUUID(), subscriptionFor(`https://${host}/send/${randomUUID()}`).json);
    assert.equal(res.status, 200, host);
  }
});

test("keys that are not valid Web Push keys are refused", async (t) => {
  const s = await setup(t);
  const good = subscriptionFor();
  const validP256 = good.json.keys.p256dh;
  const validAuth = good.json.keys.auth;
  const withKeys = (p256dh, auth) => ({ endpoint: good.json.endpoint, keys: { p256dh, auth } });

  const hybrid = Buffer.from(good.ecdh.getPublicKey());
  hybrid[0] = 6;
  const invalid = {
    "off-curve point": withKeys(Buffer.concat([Buffer.from([4]), randomBytes(64)]).toString("base64url"), validAuth),
    "compressed point": withKeys(Buffer.concat([Buffer.from([2]), randomBytes(32)]).toString("base64url"), validAuth),
    "hybrid point": withKeys(hybrid.toString("base64url"), validAuth),
    "short auth": withKeys(validP256, randomBytes(15).toString("base64url")),
    "long auth": withKeys(validP256, randomBytes(17).toString("base64url")),
    "not base64url": withKeys("not*base64!", validAuth),
    "overlong key": withKeys("A".repeat(300), validAuth),
  };
  for (const [name, subscription] of Object.entries(invalid)) {
    const res = await s.put(randomUUID(), subscription);
    assert.equal(res.status, 400, name);
    assert.deepEqual(JSON.parse(res.text), { error: "subscription.keys are not valid Web Push keys" }, name);
  }

  const missing = await s.put(randomUUID(), { endpoint: good.json.endpoint });
  assert.equal(missing.status, 400);
  assert.deepEqual(JSON.parse(missing.text), { error: "subscription.keys.p256dh and .auth are required" });
});

test("a non-finite quantity or average is refused", async (t) => {
  const s = await setup(t);
  const subscription = JSON.stringify(subscriptionFor().json);
  const body = (holding) => `{"subscription":${subscription},"holdings":[${holding}],"rules":{}}`;

  const qty = await s.call("PUT", `/devices/${randomUUID()}`, body(`{"source":"btc","qty":1e999,"avg":1}`));
  assert.equal(qty.status, 400);
  assert.deepEqual(JSON.parse(qty.text), { error: "holding btc: qty must be > 0 and avg >= 0" });

  const avg = await s.call("PUT", `/devices/${randomUUID()}`, body(`{"source":"btc","qty":1,"avg":1e999}`));
  assert.equal(avg.status, 400);
  assert.deepEqual(JSON.parse(avg.text), { error: "holding btc: qty must be > 0 and avg >= 0" });
});

test("malformed or oversized JSON gets a JSON error, not an HTML stack trace", async (t) => {
  const s = await setup(t);
  const malformed = await s.call("PUT", `/devices/${randomUUID()}`, '{"subscription": ');
  assert.equal(malformed.status, 400);
  assert.match(malformed.headers.get("content-type"), /application\/json/);
  assert.deepEqual(JSON.parse(malformed.text), { error: "The request body is invalid or too large." });
  assert.doesNotMatch(malformed.text, / at /);

  const oversized = await s.call("PUT", `/devices/${randomUUID()}`, `{"pad":"${"x".repeat(200_000)}"}`);
  assert.equal(oversized.status, 413);
  assert.deepEqual(JSON.parse(oversized.text), { error: "The request body is invalid or too large." });
});
