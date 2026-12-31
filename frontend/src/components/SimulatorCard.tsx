import { useState } from "react";
import { useApp } from "../appContext";
import type { SimFanPoint, SimWindow } from "../api";
import { fmtPct1, fmtRp, fmtRpSigned } from "../format";
import { holdingUnit } from "../holdings";
import { changeColor } from "../signal";
import { tip } from "../tips";
import type { Asset } from "../useMarket";
import { useSimulation } from "../useSimulation";
import { Term } from "./Tooltip";

const HORIZONS = [7, 30, 90] as const;
type Mode = "buy" | "hold";
type Basis = "rp" | "qty";

const QUICK_AMOUNTS = [1, 5, 10, 50];

/** Rupiah is integer-only; quantity allows decimals (grams or coins). */
function toRupiah(text: string): number {
  const n = Number(text.replace(/[^\d]/g, ""));
  return Number.isFinite(n) && n > 0 ? n : 0;
}

function toQuantity(text: string): number {
  const n = Number(text.replace(",", ".").replace(/[^\d.]/g, ""));
  return Number.isFinite(n) && n > 0 ? n : 0;
}

export function SimulatorCard({ asset, phone }: { asset: Asset; phone?: boolean }) {
  const { positions } = useApp();
  const position = positions.find((p) => p.holding.source === asset.source);
  const unit = holdingUnit(asset.meta);

  const [mode, setMode] = useState<Mode>("buy");
  const [horizon, setHorizon] = useState<(typeof HORIZONS)[number]>(30);
  const [basis, setBasis] = useState<Basis>("rp");
  const [rupiah, setRupiah] = useState("10000000");
  const [quantity, setQuantity] = useState(position ? String(position.holding.qty) : "");

  const sim = useSimulation(asset.source, horizon);
  const current = sim.data?.current;
  const priceType = mode === "buy" ? "sell" : "buyback";
  // Before /simulate answers, fall back to the signal's sell price so the
  // quantity conversion is not blank. It is replaced a moment later.
  const unitPrice = current?.[priceType] ?? current?.sell ?? asset.stats?.latest_sell_idr ?? null;

  const rpAmount =
    basis === "rp"
      ? toRupiah(rupiah)
      : unitPrice
        ? toQuantity(quantity) * unitPrice
        : 0;
  const hasAmount = rpAmount > 0;
  const idr = (pct: number) => (rpAmount * pct) / 100;

  const outcome = sim.data ? (mode === "buy" ? sim.data.buy : sim.data.hold) : null;
  const stats = outcome?.stats ?? null;
  const projection = sim.data?.projection ? (mode === "buy" ? sim.data.projection.buy : sim.data.projection.hold) : null;
  const historyDays = sim.data?.history.days ?? 0;
  // The projection panel already explains a missing projection; keep the
  // footnote for the replay caveat instead of repeating it.
  const historyWarning = sim.data?.warnings.find((w) => !w.toLowerCase().includes("forward projection"));

  const switchBasis = (next: Basis) => {
    if (next === basis) return;
    if (next === "qty") {
      const qty = unitPrice && rpAmount > 0 ? rpAmount / unitPrice : 0;
      setQuantity(qty > 0 ? String(Number(qty.toFixed(8))) : "");
    } else if (unitPrice) {
      const amount = toQuantity(quantity) * unitPrice;
      if (amount > 0) setRupiah(String(Math.round(amount)));
    }
    setBasis(next);
  };

  const horizonSeg = (
    <div className="seg" role="group" aria-label="Holding period">
      {HORIZONS.map((h) => (
        <label key={h} className="seg-opt" {...tip("sim.horizon")}>
          <input
            type="radio"
            name={`sim-horizon-${asset.source}`}
            checked={horizon === h}
            onChange={() => setHorizon(h)}
          />
          {h}D
        </label>
      ))}
    </div>
  );

  return (
    <div className={phone ? "card sim-card" : "card elev-sm sim-card"}>
      <div className="card-head">
        <div>
          <div className="card-kicker"><Term id="sim.title">What if?</Term></div>
          <span className="sim-sub">
            {mode === "buy" ? "Buy now, sell later" : "Already hold, sell later"} · {horizon} days
          </span>
        </div>
        {horizonSeg}
      </div>

      <div className="seg sim-modes" role="group" aria-label="Simulation mode">
        <label className="seg-opt" {...tip("sim.buy")}>
          <input type="radio" name={`sim-mode-${asset.source}`} checked={mode === "buy"} onChange={() => setMode("buy")} />
          Buy now
        </label>
        <label className="seg-opt" {...tip("sim.hold")}>
          <input type="radio" name={`sim-mode-${asset.source}`} checked={mode === "hold"} onChange={() => setMode("hold")} />
          I already hold
        </label>
      </div>

      <div className="sim-controls">
        <div className="seg" role="group" aria-label="Amount unit">
          <label className="seg-opt" {...tip("sim.byRupiah")}>
            <input type="radio" name={`sim-basis-${asset.source}`} checked={basis === "rp"} onChange={() => switchBasis("rp")} />
            Rp
          </label>
          <label className="seg-opt" {...tip("sim.byQuantity")}>
            <input type="radio" name={`sim-basis-${asset.source}`} checked={basis === "qty"} onChange={() => switchBasis("qty")} />
            {unit}
          </label>
        </div>
        <div className="sim-input-wrap">
          {basis === "rp" && <span className="sim-affix">Rp</span>}
          <input
            className={basis === "rp" ? "input sim-input" : "input sim-input sim-input-qty"}
            inputMode={basis === "rp" ? "numeric" : "decimal"}
            aria-label={basis === "rp" ? "Amount in rupiah" : `Quantity in ${unit}`}
            placeholder={basis === "rp" ? "10000000" : unit}
            value={basis === "rp" ? rupiah : quantity}
            onChange={(e) => (basis === "rp" ? setRupiah(e.target.value) : setQuantity(e.target.value))}
          />
          {basis === "qty" && <span className="sim-affix sim-affix-end">{unit}</span>}
        </div>
      </div>

      {basis === "rp" ? (
        <div className="sim-chips">
          {QUICK_AMOUNTS.map((m) => (
            <button key={m} className="sim-chip" onClick={() => setRupiah(String(m * 1_000_000))} {...tip("sim.quick")}>
              {m}jt
            </button>
          ))}
          {position && (
            <button
              className="sim-chip"
              onClick={() => {
                setMode("hold");
                setBasis("qty");
                setQuantity(String(position.holding.qty));
              }}
            {...tip("sim.mine")}
            >
              My {position.qtyStr}
            </button>
          )}
        </div>
      ) : (
        <span className="sim-hint">
          {position ? `You hold ${position.qtyStr}.` : "Enter grams or coins."}
        </span>
      )}

      <span className="sim-hint">
        {mode === "buy" ? (
          <>Buys at the <Term id="sim.sellPrice">sell price</Term></>
        ) : (
          <>Valued at today's <Term id="sim.buyback">buyback price</Term></>
        )}
        {current ? ` · ${fmtRp(current[priceType])}${asset.meta.unit_suffix}` : ""}
      </span>

      {sim.error ? (
        <p className="sim-note">Simulator unavailable. {sim.error}</p>
      ) : sim.loading ? (
        <p className="sim-note">Loading past prices…</p>
      ) : (
        <div className={phone ? "sim-panels sim-panels-phone" : "sim-panels"}>
          <section className="sim-panel">
            <div className="sim-panel-head">
              <span className="card-kicker"><Term id="sim.history">History</Term></span>
              <span className="meta-text">
                {stats ? `${stats.samples} window${stats.samples === 1 ? "" : "s"}` : "no windows yet"}
              </span>
            </div>
            {stats ? (
              <>
                <div className="sim-hero">
                  <span className="sim-gain" style={{ color: changeColor(stats.median) }}>
                    {hasAmount ? fmtRpSigned(idr(stats.median)) : fmtPct1(stats.median)}
                  </span>
                  {hasAmount && (
                    <span className="sim-gain-pct" style={{ color: changeColor(stats.median) }}>
                      {fmtPct1(stats.median)}
                    </span>
                  )}
                </div>
                <span className="sim-hero-label">
                  {hasAmount
                    ? `${mode === "buy" ? "Invest" : "Sell today"} ${fmtRp(rpAmount)} → ${fmtRp(rpAmount + idr(stats.median))} (median)`
                    : "Enter an amount to see rupiah outcomes"}
                </span>
                <Histogram windows={outcome?.windows ?? []} />
                <div className="sim-scale">
                  <span>worst {fmtPct1(stats.min)}</span>
                  <span><Term id="sim.median">median {fmtPct1(stats.median)}</Term></span>
                  <span>best {fmtPct1(stats.max)}</span>
                </div>
                <div className="sim-facts">
                  <span>
                    <b>{stats.win_rate}%</b> <Term id="sim.endedUp">ended up</Term>
                  </span>
                  <span>
                    <b>
                      {fmtPct1(stats.p10)} to {fmtPct1(stats.p90)}
                    </b>{" "}
                    <Term id="sim.middleRange">10–90%</Term>
                  </span>
                </div>
              </>
            ) : (
              <p className="sim-note">No completed {horizon}-day windows yet.</p>
            )}
          </section>

          <section className="sim-panel">
            <div className="sim-panel-head">
              <span className="card-kicker"><Term id="sim.projection">Projection</Term></span>
              <span className="meta-text">
                {sim.data?.projection ? `${sim.data.projection.paths.toLocaleString("id-ID")} paths` : "not enough data"}
              </span>
            </div>
            {projection && sim.data?.projection ? (
              <>
                <div className="sim-hero">
                  <span className="sim-gain" style={{ color: changeColor(projection.median) }}>
                    {hasAmount ? fmtRpSigned(idr(projection.median)) : fmtPct1(projection.median)}
                  </span>
                  {hasAmount && (
                    <span className="sim-gain-pct" style={{ color: changeColor(projection.median) }}>
                      {fmtPct1(projection.median)}
                    </span>
                  )}
                </div>
                <span className="sim-hero-label">
                  {hasAmount
                    ? `${mode === "buy" ? "Invest" : "Sell today"} ${fmtRp(rpAmount)} → ${fmtRp(rpAmount + idr(projection.median))} (median)`
                    : "Enter an amount to see rupiah outcomes"}
                </span>
                <FanChart fan={sim.data.projection.fan} />
                <div className="sim-scale">
                  <span>now</span>
                  <span>+{horizon}d</span>
                </div>
                <div className="sim-facts">
                  <span>
                    <b>{projection.win_rate}%</b> <Term id="sim.pathsUp">of paths up</Term>
                  </span>
                  <span>
                    <b>
                      {fmtPct1(projection.p10)} to {fmtPct1(projection.p90)}
                    </b>{" "}
                    <Term id="sim.projectionRange">80% range</Term>
                  </span>
                </div>
              </>
            ) : (
              <p className="sim-note">
                {historyDays > 0
                  ? `Needs about 11 days of daily prices; ${historyDays} collected so far.`
                  : "Waiting for daily price history."}
              </p>
            )}
          </section>
        </div>
      )}

      {!sim.loading && historyWarning && (
        <p className="sim-foot">
          <i className="ph ph-info" />
          {historyWarning}
        </p>
      )}
      <p className="sim-foot">
        <i className="ph ph-info" />
        <span>
          {mode === "buy" ? "Past outcomes plus a bootstrapped projection, not a forecast." : "Past holding outcomes plus a bootstrapped projection, not a forecast."}{" "}
          Both include the <Term id="sim.spread">buy/sell spread</Term>.
        </span>
      </p>
    </div>
  );
}

/** Distribution of historical window returns as bars, with the zero line and
 * median marked. Bars left of zero are losses, right are gains. */
function Histogram({ windows }: { windows: SimWindow[] }) {
  const values = windows.map((w) => w.pct);
  if (values.length === 0) return null;
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || 1;
  const BINS = 21;
  const counts = new Array<number>(BINS).fill(0);
  for (const v of values) counts[Math.min(BINS - 1, Math.floor(((v - min) / span) * BINS))]++;
  const peak = Math.max(...counts) || 1;
  const zeroLeft = min < 0 && max > 0 ? ((0 - min) / span) * 100 : null;
  const median = [...values].sort((a, b) => a - b)[Math.floor(values.length / 2)];
  const medianLeft = ((median - min) / span) * 100;

  return (
    <div className="sim-hist" aria-hidden="true" {...tip("sim.histogram")}>
      {zeroLeft != null && <span className="sim-hist-zero" style={{ left: `${zeroLeft}%` }} />}
      <span className="sim-hist-median" style={{ left: `${medianLeft}%` }} />
      {counts.map((count, i) => (
        <span
          key={i}
          className="sim-hist-bar"
          style={{
            height: `${(count / peak) * 100}%`,
            background: changeColor(min + ((i + 0.5) / BINS) * span),
          }}
        />
      ))}
    </div>
  );
}

/** Percentile fan: p10–p90 band with the median path. */
function FanChart({ fan }: { fan: SimFanPoint[] }) {
  if (fan.length < 2) return null;
  const W = 320;
  const H = 88;
  const pad = 8;
  const lows = fan.map((f) => f.p10);
  const highs = fan.map((f) => f.p90);
  const min = Math.min(...lows);
  const max = Math.max(...highs);
  const span = max - min || 1;
  const X = (i: number) => (i / (fan.length - 1)) * W;
  const Y = (v: number) => pad + (1 - (v - min) / span) * (H - pad * 2);
  const top = fan.map((f, i) => `${i ? "L" : "M"}${X(i).toFixed(1)} ${Y(f.p90).toFixed(1)}`).join(" ");
  const bottom = [...fan]
    .reverse()
    .map((f, i) => `L${X(fan.length - 1 - i).toFixed(1)} ${Y(f.p10).toFixed(1)}`)
    .join(" ");
  const median = fan.map((f, i) => `${i ? "L" : "M"}${X(i).toFixed(1)} ${Y(f.median).toFixed(1)}`).join(" ");
  const zeroY = min <= 0 && max >= 0 ? Y(0) : null;

  return (
    <svg className="sim-fan" viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img" aria-label="Projected 10th to 90th percentile range" {...tip("sim.fan")}>
      {zeroY != null && (
        <line
          x1="0"
          x2={W}
          y1={zeroY}
          y2={zeroY}
          stroke="var(--color-neutral-500)"
          strokeDasharray="4 4"
          vectorEffect="non-scaling-stroke"
        />
      )}
      <path d={`${top} ${bottom} Z`} fill="var(--color-accent)" opacity="0.16" />
      <path d={median} fill="none" stroke="var(--color-accent)" strokeWidth="1.6" vectorEffect="non-scaling-stroke" />
    </svg>
  );
}
