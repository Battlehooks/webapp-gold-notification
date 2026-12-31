import assert from "node:assert/strict";
import { test } from "node:test";

process.env.DATABASE_URL = "";
process.env.NOTIFICATION_DB_PATH = ":memory:";
process.env.ACCOUNT_ORIGIN = "http://localhost:5173";

const { noOverlap } = await import("../dist/scheduler.js");

test("a tick while the previous run is still pending does not run the job", async () => {
  let runs = 0;
  let finish;
  const tick = noOverlap("slow job", () => {
    runs++;
    return new Promise((resolve) => {
      finish = resolve;
    });
  });
  const first = tick();
  await tick();
  assert.equal(runs, 1);
  finish();
  await first;
});

test("a tick after the previous run completes runs the job again", async () => {
  let runs = 0;
  const tick = noOverlap("quick job", async () => {
    runs++;
  });
  await tick();
  await tick();
  assert.equal(runs, 2);
});

test("a rejecting job is logged, the tick does not reject, and the next tick runs", async (t) => {
  const logged = [];
  const originalError = console.error;
  console.error = (...args) => logged.push(args);
  t.after(() => {
    console.error = originalError;
  });

  let runs = 0;
  const tick = noOverlap("failing job", async () => {
    runs++;
    if (runs === 1) throw new Error("boom");
  });
  await tick();
  await tick();
  assert.equal(runs, 2);
  assert.equal(logged.length, 1);
  assert.equal(logged[0][0], "failing job failed");
});
