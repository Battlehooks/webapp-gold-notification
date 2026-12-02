import { useState } from "react";
import type { SignalEvidence } from "../api";
import { useApp } from "../appContext";
import { PriceArea } from "../components/PriceArea";
import { SignalTag } from "../components/SignalTag";
import { SimulatorCard } from "../components/SimulatorCard";
import { fmtJakarta, fmtJakartaTime, fmtPct, fmtPct1, fmtPctOrDash, fmtRp, fmtRpSigned, ordinal } from "../format";
import { goldVsRupiahLines, lastPointTime, narrationFor, priceStr } from "../model";
import { changeColor, SIG, type Signal } from "../signal";
import { groupLabel } from "../useMarket";
import { go } from "../useRoute";
import { useDecomposition } from "../useDecomposition";
import { useSeries } from "../useSeries";

const RANGES = [7, 30, 90] as const;

const MOMENTUM_LABEL: Record<string, string> = {
  rising: "Rising",
  falling: "Falling",
  flat: "Flat",
};

const TREND_LABEL: Record<string, string> = {
  up: "Up",
  down: "Down",
  flat: "Flat",
};

export function AssetDetail({ source, phone, onBack }: { source: string; phone?: boolean; onBack: () => void }) {
  const { market, positions, openAsk } = useApp();
  const [range, setRange] = useState<(typeof RANGES)[number]>(30);
  const points = useSeries(source, range, 300);
  const decomp = useDecomposition(source, market.bySource[source]?.meta.unit_suffix);

  const asset = market.bySource[source];
  const back = (
    <div>
      <button className="btn btn-ghost" onClick={onBack}>
        <i className="ph ph-arrow-left" />
        {phone ? "Back" : "Overview"}
      </button>
    </div>
  );
  if (!asset) {
    return (
      <div className="detail">
        {back}
        <p className="text-muted">{market.meta ? `Unknown asset "${source}".` : "Loading…"}</p>
      </div>
    );
  }

  const stats = asset.stats;
  const name = asset.meta.display;
  const run = market.runs[asset.group]?.[0];
  const pos = positions.find((p) => p.holding.source === source);
  const last = lastPointTime(points);
  const reason =
    narrationFor(asset, run) ??
    (stats?.signal_reasons.length ? stats.signal_reasons.join("; ") : null) ??
    (asset.loading ? "Loading…" : "No price history yet — the signal appears once market-data has collected some.");

  const prevPct = run?.stats[source]?.pct_rank_30d;
  const statCards = [
    {
      label: "30d range",
      value: stats ? fmtRp(stats.min_30d) : "—",
      note: stats ? `to ${priceStr(asset, stats.max_30d)}` : "",
    },
    {
      label: "Percentile (30d)",
      value: stats?.pct_rank_30d != null ? ordinal(stats.pct_rank_30d) : "—",
      note:
        run && prevPct != null && prevPct !== stats?.pct_rank_30d
          ? `was ${ordinal(prevPct)} at ${fmtJakartaTime(run.created_at)}`
          : "",
    },
    {
      label: "vs 30d average",
      value: fmtPctOrDash(stats?.price_vs_avg30_pct),
      note: "",
    },
    {
      label: "RSI 14",
      value: stats?.rsi_14 != null ? stats.rsi_14.toFixed(1) : "—",
      note: "",
    },
    {
      label: "Momentum (7d)",
      value: stats?.momentum ? MOMENTUM_LABEL[stats.momentum] ?? "—" : "—",
      note:
        stats?.rsi_14_delta_7d != null
          ? `RSI ${stats.rsi_14_delta_7d >= 0 ? "+" : ""}${stats.rsi_14_delta_7d.toFixed(1)} pts`
          : "",
    },
    {
      label: "Trend (50d)",
      value: stats?.trend ? TREND_LABEL[stats.trend] ?? "—" : "—",
      note: stats?.price_vs_sma50_pct != null ? `${fmtPct1(stats.price_vs_sma50_pct)} vs 50d avg` : "",
    },
    {
      label: "Long-term (200d)",
      value: stats?.long_trend ? TREND_LABEL[stats.long_trend] ?? "—" : "—",
      note:
        stats?.long_trend === "down"
          ? "bear market — BUY blocked"
          : stats?.price_vs_sma200_pct != null
            ? `${fmtPct1(stats.price_vs_sma200_pct)} vs 200d avg`
            : "",
    },
    {
      label: "MACD",
      value: stats?.macd_hist_pct != null ? fmtPct(stats.macd_hist_pct) : "—",
      note:
        stats?.macd_hist_pct != null
          ? stats.macd_hist_pct >= 0
            ? "histogram positive"
            : "histogram negative"
          : "",
    },
    {
      label: "Volatility (14d)",
      value: stats?.atr_pct_14 != null ? `${stats.atr_pct_14.toFixed(1)}%` : "—",
      note: "avg daily move",
    },
  ];
  if (stats && stats.days_of_data < 7) statCards[0].note = `only ${stats.days_of_data} day(s) of data`;

  const askQuestion = stats ? `What's driving ${name}'s ${stats.signal} signal?` : `What's happening with ${name}?`;
  const d7 = stats?.pct_change_7d;

  const chart = (
    <PriceArea
      points={points}
      avg={stats?.avg_30d}
      height={phone ? 170 : 280}
      interactive={!phone}
      daysOfData={stats?.days_of_data}
      format={(v) => priceStr(asset, v)}
    />
  );
  const rangeSeg = (
    <div className="seg" style={phone ? { display: "flex" } : undefined}>
      {RANGES.map((r) => (
        <label key={r} className="seg-opt" style={phone ? { flex: 1, justifyContent: "center" } : undefined}>
          <input type="radio" name={phone ? "rng-ph" : "rng-web"} checked={range === r} onChange={() => setRange(r)} />
          {r}D
        </label>
      ))}
    </div>
  );
  const why = (
    <div className={phone ? "card" : "card elev-sm"} style={{ padding: phone ? 14 : 18, gap: phone ? 8 : 10 }}>
      <div className="card-kicker">{stats ? `Why ${stats.signal}` : "Signal"}</div>
      <p className="why-text" style={{ fontSize: phone ? 14 : 15 }}>
        {reason}
      </p>
      {stats?.evidence && <EvidenceLine evidence={stats.evidence} signal={stats.signal} source={source} />}
    </div>
  );
  const gvrLines = goldVsRupiahLines(decomp);
  const goldVsRupiah = gvrLines.length > 0 && (
    <div className={phone ? "card" : "card elev-sm"} style={{ padding: phone ? 14 : 18, gap: phone ? 8 : 10 }}>
      <div className="card-kicker">Gold vs rupiah</div>
      {gvrLines.map((line) => (
        <p key={line.window} className="why-text" style={{ fontSize: phone ? 14 : 15 }}>
          {line.text}
        </p>
      ))}
    </div>
  );
  const votes = (
    <div className={phone ? "card" : "card elev-sm"} style={{ padding: phone ? 14 : 18, gap: phone ? 10 : 12 }}>
      <div className="card-kicker">Model votes</div>
      {stats ? (
        <div className={phone ? "vote-row vote-row-phone" : "vote-row"}>
          <span style={{ color: "var(--color-neutral-300)" }}>Rule signal</span>
          <span style={{ fontWeight: 500, color: SIG[stats.signal].fg }}>{stats.signal}</span>
          {!phone && (
            <div className="vote-bar">
              <div style={{ width: "100%", background: SIG[stats.signal].fg }} />
            </div>
          )}
          <span className="vote-conf">rule</span>
        </div>
      ) : (
        <span className="meta-text">No rule signal yet.</span>
      )}
      <span className="meta-text">No ML models run for this group yet.</span>
    </div>
  );
  const position = pos && (
    <div className={phone ? "card" : "card elev-sm"} style={{ padding: phone ? 14 : 18, gap: phone ? 4 : 8 }}>
      <div className="card-kicker">My position</div>
      <span style={{ fontSize: phone ? 20 : 24, fontWeight: 500 }}>{pos.value == null ? "—" : fmtRp(pos.value)}</span>
      <span style={{ fontSize: phone ? 12 : 13, color: "var(--color-neutral-300)" }}>
        {pos.qtyStr} · avg {fmtRp(pos.holding.avg)}
        {asset.meta.unit_suffix}
      </span>
      {pos.pl != null && (
        <span style={{ fontSize: phone ? 13 : 14, color: changeColor(pos.pl) }}>{fmtRpSigned(pos.pl)} unrealised</span>
      )}
    </div>
  );

  if (phone) {
    return (
      <>
        {back}
        <div className="phone-detail-head">
          <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
            <span style={{ fontSize: 15, fontWeight: 500 }}>{name}</span>
            <span className="phone-big">{priceStr(asset)}</span>
            <span style={{ fontSize: 13, color: changeColor(d7) }}>{fmtPctOrDash(d7)} · 7d</span>
          </div>
          <SignalTag signal={stats?.signal} loading={asset.loading} size="md" />
        </div>
        {rangeSeg}
        {chart}
        <SimulatorCard asset={asset} phone />
        <div className="stat-grid-phone">
          {statCards.map((s) => (
            <div key={s.label} className="card" style={{ padding: "10px 12px", gap: 0 }}>
              <span className="stat-label" style={{ fontSize: 10 }}>
                {s.label}
              </span>
              <span style={{ fontSize: 17, fontWeight: 500 }}>{s.value}</span>
            </div>
          ))}
        </div>
        {why}
        {goldVsRupiah}
        {votes}
        {position}
        <button className="btn btn-primary" onClick={() => openAsk(askQuestion)}>
          <i className="ph ph-sparkle" />
          Ask about {name}
        </button>
      </>
    );
  }

  return (
    <div className="detail">
      {back}
      <div className="detail-head">
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <h3 style={{ margin: 0 }}>{name}</h3>
            <button className="tag tag-neutral tag-btn" onClick={() => go("/")}>
              {groupLabel(asset.group)}
            </button>
            {pos && <span className="tag tag-accent">Owned</span>}
          </div>
          <div className="pf-value-row">
            <span className="detail-price">{priceStr(asset)}</span>
            <span style={{ fontSize: 15, color: changeColor(d7) }}>{fmtPctOrDash(d7)} · 7d</span>
          </div>
          <span className="meta-text">
            Live rule signal{last ? ` · last price ${fmtJakarta(last)}` : ""}
          </span>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <button className="btn btn-secondary" onClick={() => openAsk(askQuestion)}>
            <i className="ph ph-sparkle" />
            Ask about {name}
          </button>
          <SignalTag signal={stats?.signal} loading={asset.loading} size="lg" />
        </div>
      </div>

      <div className="card elev-sm" style={{ padding: "16px 18px", gap: 10 }}>
        <div className="chart-head">
          {rangeSeg}
          {stats && (
            <span className="avg-legend">
              <span />
              30d average
            </span>
          )}
        </div>
        {chart}
      </div>

      <SimulatorCard asset={asset} />

      <div className="stat-grid">
        {statCards.map((s) => (
          <div key={s.label} className="card elev-sm" style={{ padding: "12px 14px", gap: 2 }}>
            <span className="stat-label">{s.label}</span>
            <span className="stat-value">{s.value}</span>
            <span className="meta-text">{s.note}</span>
          </div>
        ))}
      </div>

      <div className="detail-cards">
        {why}
        {goldVsRupiah}
        {votes}
        {position}
      </div>
    </div>
  );
}

/** The base rate beside the label: the frozen backtest, then the live record. */
function EvidenceLine({ evidence, signal, source }: { evidence: SignalEvidence; signal: Signal; source: string }) {
  const h = evidence.historical;
  const live = evidence.live;
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
      {h ? (
        <span className="meta-text">
          Backtest since {h.window.from.slice(0, 4)}: {h.samples} {signal} days · {h.up_rate}% up
          after 30d · median {h.median}% · any day {h.baseline.up_rate}%
        </span>
      ) : (
        <span className="meta-text">{evidence.historical_note}</span>
      )}
      {live.samples > 0 ? (
        <span className="meta-text">
          Live since {live.since}: {live.samples} closed · {live.up_rate}% up
          {live.baseline ? ` · any day ${live.baseline.up_rate}%` : ""}
        </span>
      ) : (
        <span className="meta-text">
          Live record: collecting 30d windows ({live.samples}/{live.needed}).
        </span>
      )}
      <a className="evidence-link" href={`#/track-record/${encodeURIComponent(source)}`}>
        Full track record
      </a>
    </div>
  );
}
