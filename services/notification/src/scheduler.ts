/**
 * The service's clock. Two jobs:
 *
 *  - Narration: has Insight write the routine AI analysis the dashboard
 *    shows (crypto every 4h, gold and fx daily) -- ported from the root project's
 *    trend_summary.py cron entrypoints, now in-process via node-cron.
 *  - Alerts (alerts.ts): holdings P/L every minute, signal flips and sudden
 *    moves every 5 minutes, delivered as Web Push to every browser that
 *    turned alerts on.
 *
 * Every job catches its own errors: an unhandled rejection would take the
 * whole process down.
 */
import cron from "node-cron";
import * as alerts from "./alerts.js";
import { config } from "./config.js";
import * as db from "./db.js";
import * as insight from "./insightClient.js";
import * as marketData from "./marketDataClient.js";

const SUDDEN_MOVE_STATE_KEY = "sudden_move_crypto_last_sent";

async function runNarration(group: string, banner?: string): Promise<void> {
  const result = await insight.narrate(group, banner);
  console.log(`narration stored for group=${group}: ${result.title}`);
}

async function checkSuddenMove(): Promise<void> {
  const check = await marketData.getSuddenMoveCheck();
  if (!check.move) return;

  const lastSent = await db.getState(SUDDEN_MOVE_STATE_KEY);
  if (lastSent) {
    const elapsedMin = (Date.now() - new Date(lastSent.replace(" ", "T") + "Z").getTime()) / 60000;
    if (elapsedMin < config.suddenMoveCooldownMin) return;
  }

  const { source, pct } = check.move;
  const arrow = pct > 0 ? "▲" : "▼";
  const why = config.narrationEnabled
    ? await insight.whyMoved(source.toUpperCase(), pct).catch(() => null)
    : null;
  let banner = `\u{1F6A8} Sudden move alert -- ${source.toUpperCase()} ${arrow} ${Math.abs(pct).toFixed(1)}% in the last ${check.window_min} min`;
  if (why) banner += `\n${why}`;

  // Cooldown first: a failing narration or push must not re-fire every 5 min.
  await db.setState(SUDDEN_MOVE_STATE_KEY, new Date().toISOString().slice(0, 19).replace("T", " "));
  await alerts.pushSuddenMove(source, pct, check.window_min, why);
  if (config.narrationEnabled) {
    await runNarration("crypto", banner).catch((err) => console.error("sudden-move narration failed", err));
  }
}

/** Skips a tick while the previous run is still going, so a slow job cannot
 * overlap itself and send duplicate alerts. Errors are logged, never thrown. */
export function noOverlap(name: string, job: () => Promise<void>): () => Promise<void> {
  let running = false;
  return async () => {
    if (running) return;
    running = true;
    try {
      await job();
    } catch (err) {
      console.error(`${name} failed`, err);
    } finally {
      running = false;
    }
  };
}

function every(expr: string, name: string, job: () => Promise<void>): void {
  cron.schedule(expr, noOverlap(name, job));
}

export function start(): void {
  if (config.narrationEnabled) {
    every("0 */4 * * *", "crypto narration", () => runNarration("crypto"));
    every("30 23 * * *", "gold narration", () => runNarration("gold"));
    every("35 23 * * *", "fx narration", () => runNarration("fx"));
  }
  every("*/5 * * * *", "sudden-move check", checkSuddenMove);
  every("*/5 * * * *", "signal check", alerts.checkSignals);
  every("* * * * *", "holdings check", alerts.checkPositions);
  const narration = config.narrationEnabled
    ? "narration crypto=4h gold=daily@23:30 UTC fx=daily@23:35 UTC"
    : "narration off (NARRATION_ENABLED=0)";
  console.log(
    `scheduler started: ${narration}; alerts holdings=1min signals+sudden-move=5min`
  );
}

export const _internal = { runNarration, checkSuddenMove };
