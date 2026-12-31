import assert from "node:assert/strict";
import { once } from "node:events";
import http from "node:http";
import { test } from "node:test";
import express from "express";

const origin = "http://localhost:5173";
process.env.DATABASE_URL = "";
process.env.NOTIFICATION_DB_PATH = ":memory:";
process.env.ACCOUNT_ORIGIN = origin;

const { accountRouter } = await import("../dist/accountApi.js");

// Each test uses its own client addresses: the sign-in limits are kept per
// process, so a client used in one test would start the next one with a count.
async function start(t) {
  const app = express();
  app.set("trust proxy", 1);
  app.use("/account", accountRouter);
  const server = http.createServer(app);
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  t.after(() => new Promise((resolve) => {
    server.closeAllConnections();
    server.close(resolve);
  }));
  const base = `http://127.0.0.1:${server.address().port}/account`;

  async function post(path, ip, body) {
    const response = await fetch(base + path, {
      method: "POST",
      headers: { Origin: origin, "Content-Type": "application/json", "X-Forwarded-For": ip },
      body: JSON.stringify(body),
    });
    return { status: response.status, headers: response.headers, text: await response.text() };
  }
  return { post };
}

test("50 simultaneous sign-ins from distinct clients all succeed", async (t) => {
  const { post } = await start(t);
  const account = { email: "burst@example.test", password: "burst-test-password" };
  assert.equal((await post("/register", "10.20.0.1", account)).status, 201);

  const logins = await Promise.all(
    Array.from({ length: 50 }, (_, i) => post("/login", `10.20.1.${i + 1}`, account))
  );
  assert.deepEqual(logins.map((r) => r.status), Array(50).fill(200));
});

test("41 wrong passwords from one client: the 41st is refused, other clients still sign in", async (t) => {
  const { post } = await start(t);
  const account = { email: "limit@example.test", password: "limit-test-password" };
  assert.equal((await post("/register", "10.21.0.1", account)).status, 201);

  const wrong = { ...account, password: "wrong-password-value" };
  const responses = [];
  for (let i = 0; i < 41; i++) responses.push(await post("/login", "10.21.1.1", wrong));

  assert.deepEqual(responses.slice(0, 40).map((r) => r.status), Array(40).fill(401));
  const refused = responses[40];
  assert.equal(refused.status, 429);
  assert.match(refused.headers.get("retry-after"), /^\d+$/);
  assert.deepEqual(JSON.parse(refused.text), { error: "Too many sign-in attempts. Try again shortly." });

  assert.equal((await post("/login", "10.21.2.1", account)).status, 200);
});
