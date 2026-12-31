const MARKET_DATA_URL = import.meta.env.VITE_MARKET_DATA_URL || "http://localhost:8001";
const INSIGHT_URL = import.meta.env.VITE_INSIGHT_URL || "http://localhost:8002";
export const NOTIFICATION_URL = import.meta.env.VITE_NOTIFICATION_URL || "http://localhost:3000";
const AGENT_URL = (import.meta.env.VITE_AGENT_URL ?? "").trim();
/** The Agent page and its links appear only when VITE_AGENT_URL is set. */
export const agentEnabled = AGENT_URL !== "";

export interface SourceMeta {
  display: string;
  unit_suffix: string;
}

export interface GroupsResponse {
  sources: Record<string, SourceMeta>;
  groups: Record<string, { sources: string[] }>;
}

export interface PricePoint {
  sell: number;
  buyback: number;
  fetched_at: string;
}

export interface WatchlistPoint {
  session_date: string;
  value: number;
}

export interface WatchlistQuote {
  sampled_at: string;
  last: number;
  bid: number;
  ask: number;
}

export type WatchlistPriceType = "close" | "indicative" | "nav" | "midpoint" | "purchase-close";

export interface WatchlistAsset {
  id: string;
  symbol: string;
  name: string;
  category: string;
  currency: "IDR" | "USD";
  unit: string;
  listing_url: string;
  quote_provider: string;
  latest: (WatchlistPoint & { provider: string; price_type: WatchlistPriceType }) | null;
  quote: WatchlistQuote | null;
  /** Null when there is no daily history, or the rule does not suit the asset. */
  signal: { signal: "BUY" | "SELL" | "WAIT"; reasons: string[]; days_of_data: number } | null;
}

export interface WatchlistHistory {
  asset_id: string;
  provider: string | null;
  price_type: WatchlistPriceType | null;
  points: WatchlistPoint[];
  intraday: WatchlistQuote[];
}

export interface SignalEvidenceBaseline {
  up_rate: number;
  median: number;
  mean?: number;
  tail_loss_rate: number;
}

/** What this label has actually done 30 days after the decision. */
export interface SignalEvidence {
  horizon_days: number;
  /** Frozen backtest of the deployed rule. In-sample: context, not a forecast. */
  historical: {
    window: { from: string; to: string; samples: number };
    samples: number;
    episodes: number;
    up_rate: number;
    median: number;
    mean: number;
    tail_loss_rate: number;
    baseline: SignalEvidenceBaseline;
    sufficient: boolean;
  } | null;
  historical_note: string | null;
  /** Recorded from deploy day, scored only against prices dated after the call. */
  live: {
    since: string | null;
    horizon_days: number;
    samples: number;
    up_rate: number | null;
    median: number | null;
    tail_loss_rate: number | null;
    baseline: SignalEvidenceBaseline | null;
    sufficient: boolean;
    needed: number;
  };
}

/** Live record for one label: decisions made since deploy, scored only on later prices. */
export interface TrackRecordLive {
  since: string | null;
  horizon_days: number;
  samples: number;
  up_rate: number | null;
  median: number | null;
  tail_loss_rate: number | null;
  baseline: SignalEvidenceBaseline | null;
  sufficient: boolean;
  needed: number;
  first_scorable_on: string | null;
}

export interface TrackRecordLabel {
  signal: "BUY" | "SELL" | "WAIT";
  /** Frozen replay of the deployed rule. Percentages are already in percent units. */
  historical: {
    samples: number;
    episodes: number;
    up_rate: number;
    median: number;
    mean: number;
    tail_loss_rate: number;
    edge_mean_pct: number;
    edge_median_pct: number;
    mean_ci: [number, number] | null;
    sufficient: boolean;
  } | null;
  live: TrackRecordLive;
}

export interface TrackRecordSource {
  source: string;
  window: { from: string; to: string; samples: number };
  baseline: { up_rate: number; median: number; mean: number; tail_loss_rate: number };
  /** Too little history to judge: show no labels or edges. */
  thin: boolean;
  /** Always BUY, SELL, WAIT in that order. */
  labels: TrackRecordLabel[];
}

export interface TrackRecord {
  horizon_days: number;
  /** Round-trip cost in basis points: entry at sell price, exit at buyback. */
  cost_bps: number;
  min_live_samples: number;
  sources: TrackRecordSource[];
}

export interface SignalStats {
  latest_sell_idr: number;
  pct_change_7d: number | null;
  pct_change_14d: number | null;
  pct_change_30d: number | null;
  min_30d: number;
  max_30d: number;
  avg_30d: number;
  volatility_daily_pct: number | null;
  volatility_20d_pct: number | null;
  days_of_data: number;
  rsi_14: number | null;
  /** RSI-14 now minus RSI-14 seven days ago, in points. */
  rsi_14_delta_7d: number | null;
  /** Direction of that RSI change: the BUY-side momentum gate. */
  momentum: "rising" | "falling" | "flat" | null;
  /** MACD histogram (12/26/9) as a percent of price. */
  macd_hist_pct: number | null;
  /** Average absolute daily move over 14 days, percent of price. */
  atr_pct_14: number | null;
  sma_20: number | null;
  sma_50: number | null;
  price_vs_sma20_pct: number | null;
  price_vs_sma50_pct: number | null;
  sma20_vs_sma50_pct: number | null;
  /** 10-day change of the 50-day average, percent. */
  sma50_slope_pct: number | null;
  /** Price above a rising 50d average (up), below a falling one (down). */
  trend: "up" | "down" | "flat" | null;
  sma_200: number | null;
  price_vs_sma200_pct: number | null;
  /** 20-day change of the 200-day average, percent. */
  sma200_slope_pct: number | null;
  /** Long-term regime; "down" withholds BUY (confirmed bear market). */
  long_trend: "up" | "down" | "flat" | null;
  pct_rank_30d: number | null;
  price_vs_avg30_pct: number | null;
  signal: "BUY" | "SELL" | "WAIT";
  signal_reasons: string[];
  /** Base rate beside the label: frozen backtest plus the live record. */
  evidence?: SignalEvidence;
}

export interface GroupSignalsResponse {
  group: string;
  sources: Record<string, SignalStats>;
}

export interface DecompositionWindow {
  base_date: string;
  /** % change of the gold price in rupiah. */
  idr_pct: number;
  /** % change of gold priced in dollars (gold_idr / usdidr). */
  gold_usd_pct: number;
  /** % change of USD/IDR; positive means the rupiah weakened. */
  usdidr_pct: number;
}

/** Gold price move split into "gold itself" vs "rupiah" (market-data). */
export interface Decomposition {
  source: string;
  fx_source: string;
  as_of: string | null;
  latest: { gold_idr: number; usdidr: number; gold_usd: number } | null;
  windows: {
    "7d": DecompositionWindow | null;
    "30d": DecompositionWindow | null;
  };
}

export interface SimStats {
  samples: number;
  min: number;
  p10: number;
  p25: number;
  median: number;
  p75: number;
  p90: number;
  max: number;
  mean: number;
  /** Share of historical windows that ended above break-even, 0-100. */
  win_rate: number;
}

export interface SimWindow {
  entry_date: string;
  exit_date: string;
  pct: number;
}

export interface SimOutcome {
  stats: SimStats | null;
  windows: SimWindow[];
}

export interface SimFanPoint {
  day: number;
  p10: number;
  median: number;
  p90: number;
}

/** "What if I buy / hold for N days", from market-data's simulation engine.
 * Percentages only: the client scales them by the user's amount. */
export interface Simulation {
  source: string;
  as_of: string | null;
  horizon_days: number;
  lookback_days: number;
  current: { sell: number; buyback: number; fetched_at: string } | null;
  history: { from: string | null; to: string | null; days: number };
  buy: SimOutcome;
  hold: SimOutcome;
  projection: {
    paths: number;
    buy: SimStats | null;
    hold: SimStats | null;
    fan: SimFanPoint[];
  } | null;
  warnings: string[];
}

export interface AnalysisRun {
  group_name: string;
  created_at: string;
  stats: Record<string, SignalStats>;
  reasoning: { per_source: Record<string, string>; overview: string } | null;
  headlines: string[];
  banner: string | null;
  summary_text: string;
}

export class ApiError extends Error {
  readonly status: number;
  /** Seconds from the Retry-After header; null when absent or not a positive number. */
  readonly retryAfter: number | null;

  constructor(message: string, status: number, retryAfter: number | null) {
    super(message);
    this.status = status;
    this.retryAfter = retryAfter;
  }
}

function parseRetryAfter(header: string | null): number | null {
  const seconds = Number(header);
  return header && Number.isFinite(seconds) && seconds > 0 ? seconds : null;
}

async function getJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init);
  if (!res.ok) {
    const body = await res.text().catch(() => "");
    throw new ApiError(
      `${res.status} ${res.statusText}: ${body.slice(0, 200)}`,
      res.status,
      parseRetryAfter(res.headers.get("Retry-After")),
    );
  }
  return res.json() as Promise<T>;
}

export const marketData = {
  watchlist: (signal: AbortSignal) =>
    getJson<{ assets: WatchlistAsset[] }>(`${MARKET_DATA_URL}/watchlist/assets`, { signal }),
  watchlistHistory: (id: string, signal: AbortSignal, days = 90) =>
    getJson<WatchlistHistory>(`${MARKET_DATA_URL}/watchlist/assets/${encodeURIComponent(id)}/history?days=${days}`, { signal }),
  sources: () => getJson<GroupsResponse>(`${MARKET_DATA_URL}/sources`),
  prices: (source: string, days = 30, maxPoints?: number) =>
    getJson<{ source: string; points: PricePoint[] }>(
      `${MARKET_DATA_URL}/prices/${source}?days=${days}` +
        (maxPoints ? `&max_points=${maxPoints}` : "")
    ),
  groupSignals: (group: string, days = 30) =>
    getJson<GroupSignalsResponse>(`${MARKET_DATA_URL}/signals?group=${group}&days=${days}`),
  decomposition: (source: string) => getJson<Decomposition>(`${MARKET_DATA_URL}/decomposition/${source}`),
  simulate: (source: string, horizonDays: number, lookbackDays = 365) =>
    getJson<Simulation>(
      `${MARKET_DATA_URL}/simulate/${source}?horizon_days=${horizonDays}&lookback_days=${lookbackDays}`
    ),
  evidence: () => getJson<TrackRecord>(`${MARKET_DATA_URL}/evidence`),
};

export const insight = {
  analysis: (group: string) => getJson<AnalysisRun>(`${INSIGHT_URL}/analysis/${group}`),
  history: (group: string, limit = 2) =>
    getJson<{ group: string; runs: AnalysisRun[] }>(
      `${INSIGHT_URL}/analysis/${group}/history?limit=${limit}`
    ),
  // `context` is per-turn background (the user's holdings); insight never stores it.
  chat: (chatId: string, message: string, context?: string) =>
    getJson<{ chat_id: string; reply: string }>(`${INSIGHT_URL}/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat_id: chatId, message, context: context || undefined }),
    }),
};

export const agent = {
  chat: (token: string, sessionId: string, message: string) =>
    getJson<{ session_id: string; reply: string }>(`${AGENT_URL}/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "x-agent-token": token },
      body: JSON.stringify({ session_id: sessionId, message }),
    }),
};

export interface AlertRules {
  /** Alert when a holding's P/L reaches +N% (null = off). */
  takeProfitPct: number | null;
  /** Alert when a holding's P/L falls to -N% (null = off). */
  stopLossPct: number | null;
  signalChanges: boolean;
  suddenMoves: boolean;
}

export interface PushDevice {
  subscription: PushSubscriptionJSON;
  holdings: { source: string; qty: number; avg: number }[];
  rules: AlertRules;
}

/** The Notification service's push alerts. */
export const pushAlerts = {
  publicKey: () => getJson<{ publicKey: string }>(`${NOTIFICATION_URL}/push/public-key`),
  save: (deviceId: string, device: PushDevice) =>
    getJson<{ ok: boolean }>(`${NOTIFICATION_URL}/push/devices/${deviceId}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(device),
    }),
  remove: (deviceId: string) =>
    getJson<{ ok: boolean }>(`${NOTIFICATION_URL}/push/devices/${deviceId}`, { method: "DELETE" }),
  test: (deviceId: string) =>
    getJson<{ ok: boolean }>(`${NOTIFICATION_URL}/push/devices/${deviceId}/test`, { method: "POST" }),
};
