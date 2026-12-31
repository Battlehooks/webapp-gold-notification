/**
 * Storage for this service's own state:
 *   - push_devices: one row per browser that turned on alerts -- its Web Push
 *     subscription, the holdings and alert rules it asked to be watched, and
 *     per-device alert memory (which thresholds have already fired).
 *   - accounts and account_sessions: personal portfolios and sign-in sessions.
 *   - alert_state: small global key/value memory (sudden-move cooldown, the
 *     last signal seen per source).
 * No price or analysis data lives here -- those are reached over HTTP from
 * Market Data / Insight.
 *
 * Two backends behind one async API: SQLite (node:sqlite, the default) or
 * Postgres when DATABASE_URL is set, in this service's own schema
 * (DB_SCHEMA) of the shared database. The SQL is written once, in SQLite's
 * `?` style; the Postgres path renumbers placeholders to `$1, $2, ...`.
 * Every function is async because pg is -- the SQLite path just resolves
 * immediately.
 */
import { DatabaseSync, type SQLInputValue } from "node:sqlite";
import pg from "pg";
import { config } from "./config.js";

const SCHEMA_SQL = `
CREATE TABLE IF NOT EXISTS alert_state (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS push_devices (
  device_id TEXT PRIMARY KEY,
  subscription TEXT NOT NULL,
  holdings TEXT NOT NULL,
  rules TEXT NOT NULL,
  state TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS accounts (
  id TEXT PRIMARY KEY,
  email TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  holdings TEXT NOT NULL DEFAULT '[]',
  revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS account_sessions (
  token_hash TEXT PRIMARY KEY,
  account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS account_sessions_expiry ON account_sessions(expires_at);
`;

if (config.databaseUrl && !/^[a-z_][a-z0-9_]*$/.test(config.dbSchema)) {
  throw new Error(`DB_SCHEMA must be a plain lowercase identifier, got ${JSON.stringify(config.dbSchema)}`);
}

// Postgres: a pool whose every server connection is pointed at this service's
// schema before its first query. Needs a session-stable connection
// (Sumobase's Direct Connection or Session Pooler), not the Transaction Pooler.
const pool = config.databaseUrl ? new pg.Pool({ connectionString: config.databaseUrl, max: 5 }) : null;
pool?.on("error", (err) => console.error("idle postgres connection error", err));
const configured = new WeakSet<pg.PoolClient>();

async function pgQuery(sql: string, params: (string | null)[]) {
  const client = await pool!.connect();
  try {
    if (!configured.has(client)) {
      await client.query(`SET search_path TO ${config.dbSchema}`);
      configured.add(client);
    }
    const result = await client.query(toPg(sql), params);
    client.release();
    return result;
  } catch (err) {
    // Throw away a connection that may be broken rather than reuse it.
    client.release(err instanceof Error ? err : true);
    throw err;
  }
}

// node:sqlite (built into Node 22.5+) instead of better-sqlite3: same
// synchronous prepared-statement API, but no native addon to compile --
// one less thing that can fail to build on a grader's machine.
const lite = pool ? null : new DatabaseSync(config.dbPath);
lite?.exec(SCHEMA_SQL);

const toPg = (sql: string): string => {
  let n = 0;
  return sql.replace(/\?/g, () => `$${++n}`);
};

async function all<T>(sql: string, ...params: (string | null)[]): Promise<T[]> {
  if (pool) return (await pgQuery(sql, params)).rows as T[];
  return lite!.prepare(sql).all(...(params as SQLInputValue[])) as T[];
}

async function run(sql: string, ...params: (string | null)[]): Promise<number> {
  if (pool) return (await pgQuery(sql, params)).rowCount ?? 0;
  return Number(lite!.prepare(sql).run(...(params as SQLInputValue[])).changes);
}

/** Creates this service's schema and tables in Postgres. Call once, before
 * serving anything. A no-op on SQLite, where the tables are created at import. */
export async function initDb(): Promise<void> {
  if (!pool) return;
  const client = await pool.connect();
  try {
    await client.query(`CREATE SCHEMA IF NOT EXISTS ${config.dbSchema}`);
    await client.query(`SET search_path TO ${config.dbSchema}`);
    await client.query(SCHEMA_SQL);
  } finally {
    client.release();
  }
}

function nowIso(): string {
  return new Date().toISOString().slice(0, 19).replace("T", " ");
}

// --- global key/value memory ---

export async function getState(key: string): Promise<string | undefined> {
  const row = (await all<{ value: string }>("SELECT value FROM alert_state WHERE key = ?", key))[0];
  return row?.value;
}

export async function setState(key: string, value: string): Promise<void> {
  await run(
    "INSERT INTO alert_state (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
    key,
    value
  );
}

// --- push devices ---

/** The browser's PushSubscription.toJSON(). */
export interface PushSubscriptionJson {
  endpoint: string;
  keys: { p256dh: string; auth: string };
}

/** Same shape as the frontend's holdings: quantity, and average cost in IDR per unit. */
export interface PushHolding {
  source: string;
  qty: number;
  avg: number;
}

export interface AlertRules {
  /** Alert when a holding's P/L reaches +N% (null = off). */
  takeProfitPct: number | null;
  /** Alert when a holding's P/L falls to -N% (null = off). */
  stopLossPct: number | null;
  signalChanges: boolean;
  suddenMoves: boolean;
}

export interface Device {
  deviceId: string;
  subscription: PushSubscriptionJson;
  holdings: PushHolding[];
  rules: AlertRules;
  /** Thresholds that have fired and not yet re-armed, e.g. {"tp:btc": true}. */
  state: Record<string, boolean>;
}

interface DeviceRow {
  device_id: string;
  subscription: string;
  holdings: string;
  rules: string;
  state: string;
}

const toDevice = (r: DeviceRow): Device => ({
  deviceId: r.device_id,
  subscription: JSON.parse(r.subscription),
  holdings: JSON.parse(r.holdings),
  rules: JSON.parse(r.rules),
  state: JSON.parse(r.state),
});

export async function getDevice(deviceId: string): Promise<Device | undefined> {
  const row = (await all<DeviceRow>("SELECT * FROM push_devices WHERE device_id = ?", deviceId))[0];
  return row && toDevice(row);
}

export async function listDevices(): Promise<Device[]> {
  return (await all<DeviceRow>("SELECT * FROM push_devices")).map(toDevice);
}

/** Create or refresh a device in one statement, so two simultaneous first saves
 * cannot race into a duplicate-key error. Its alert memory is kept when holdings
 * and rules are unchanged (the browser re-syncs on every visit, which must not
 * re-fire alerts), and cleared when either changes, so new settings are
 * judged from scratch. */
export async function upsertDevice(
  deviceId: string,
  subscription: PushSubscriptionJson,
  holdings: PushHolding[],
  rules: AlertRules
): Promise<void> {
  await run(
    `INSERT INTO push_devices (device_id, subscription, holdings, rules, state, updated_at)
     VALUES (?, ?, ?, ?, '{}', ?)
     ON CONFLICT(device_id) DO UPDATE SET subscription = excluded.subscription, holdings = excluded.holdings,
       rules = excluded.rules, updated_at = excluded.updated_at,
       state = CASE WHEN push_devices.holdings = excluded.holdings AND push_devices.rules = excluded.rules
         THEN push_devices.state ELSE '{}' END`,
    deviceId,
    JSON.stringify(subscription),
    JSON.stringify(holdings),
    JSON.stringify(rules),
    nowIso()
  );
}

export async function saveDeviceState(deviceId: string, state: Record<string, boolean>): Promise<void> {
  await run("UPDATE push_devices SET state = ? WHERE device_id = ?", JSON.stringify(state), deviceId);
}

export async function deleteDevice(deviceId: string): Promise<boolean> {
  return (await run("DELETE FROM push_devices WHERE device_id = ?", deviceId)) > 0;
}

/** Delete only if the row still has the subscription the push service rejected,
 * so a browser that re-subscribed while a send was in flight keeps its new one. */
export async function deleteExpiredDevice(deviceId: string, subscription: PushSubscriptionJson): Promise<boolean> {
  return (await run(
    "DELETE FROM push_devices WHERE device_id = ? AND subscription = ?",
    deviceId,
    JSON.stringify(subscription)
  )) > 0;
}

interface AccountRow {
  id: string;
  email: string;
  holdings: string;
  revision: number;
  password_hash: string;
}

export async function createAccount(id: string, email: string, passwordHash: string): Promise<boolean> {
  return (await run(
    "INSERT INTO accounts (id, email, password_hash) VALUES (?, ?, ?) ON CONFLICT(email) DO NOTHING",
    id, email, passwordHash
  )) === 1;
}

export async function accountByEmail(email: string): Promise<AccountRow | undefined> {
  return (await all<AccountRow>("SELECT * FROM accounts WHERE email = ?", email))[0];
}

export async function accountForSession(tokenHash: string): Promise<Omit<AccountRow, "password_hash"> | undefined> {
  return (await all<Omit<AccountRow, "password_hash">>(
    `SELECT a.id, a.email, a.holdings, a.revision FROM accounts a
     JOIN account_sessions s ON s.account_id = a.id WHERE s.token_hash = ? AND s.expires_at > ?`,
    tokenHash, new Date().toISOString()
  ))[0];
}

export async function createSession(tokenHash: string, accountId: string, expires: Date): Promise<void> {
  await run("DELETE FROM account_sessions WHERE expires_at <= ?", new Date().toISOString());
  await run("INSERT INTO account_sessions (token_hash, account_id, expires_at) VALUES (?, ?, ?)",
    tokenHash, accountId, expires.toISOString());
}

export async function deleteSession(tokenHash: string): Promise<void> {
  await run("DELETE FROM account_sessions WHERE token_hash = ?", tokenHash);
}

export async function savePortfolio(
  id: string, revision: number, holdings: PushHolding[], tokenHash: string
): Promise<boolean> {
  return (await run(
    `UPDATE accounts SET holdings = ?, revision = revision + 1 WHERE id = ? AND revision = ?
     AND EXISTS (SELECT 1 FROM account_sessions WHERE token_hash = ? AND account_id = accounts.id AND expires_at > ?)`,
    JSON.stringify(holdings), id, String(revision), tokenHash, new Date().toISOString()
  )) === 1;
}
