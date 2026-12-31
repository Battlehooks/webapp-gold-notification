import { useEffect } from "react";
import type { TrackRecordLabel, TrackRecordLive, TrackRecordSource } from "../api";
import { useApp } from "../appContext";
import { SignalTag } from "../components/SignalTag";
import { fmtPct1 } from "../format";
import { useEvidence } from "../useEvidence";
import "./TrackRecord.css";

const CAVEAT =
  "These numbers come from replaying the deployed rule over past prices. The rule's thresholds were chosen on this same history, so this is context, not a forecast. Not financial advice.";
const EPISODE_NOTE = "Days are overlapping 30-day windows, so independent samples are closer to episodes.";

const pct = (value: number) => `${value.toFixed(1)}%`;
const sectionId = (source: string) => `track-${source}`;

function ciText(ci: [number, number] | null): string {
  return ci ? `${fmtPct1(ci[0])} .. ${fmtPct1(ci[1])}` : "—";
}

/** True when the baseline mean sits inside the label's mean CI. */
function insideCi(ci: [number, number] | null, baselineMean: number): boolean {
  return ci !== null && ci[0] <= baselineMean && baselineMean <= ci[1];
}

/** Largest |mean edge| in a source, so each diverging bar is scaled within its asset. */
function edgeScale(labels: TrackRecordLabel[]): number {
  return Math.max(0.01, ...labels.flatMap((l) => (l.historical ? [Math.abs(l.historical.edge_mean_pct)] : [])));
}

export function TrackRecord({ source, phone, onBack }: { source?: string; phone?: boolean; onBack?: () => void }) {
  const { data, loading, error } = useEvidence();
  const { market } = useApp();

  useEffect(() => {
    if (!source || !data) return;
    document.getElementById(sectionId(source))?.scrollIntoView({ block: "start" });
  }, [source, data]);

  return (
    <section className={phone ? "track-record track-record-phone" : "track-record"} aria-labelledby="track-record-title">
      {onBack && (
        <div>
          <button className="btn btn-ghost" onClick={onBack}>
            <i className="ph ph-arrow-left" />
            Back
          </button>
        </div>
      )}
      {phone ? (
        <span className="phone-title" id="track-record-title">Track record</span>
      ) : (
        <h3 id="track-record-title" style={{ margin: 0 }}>Track record</h3>
      )}
      <p className="banner track-caveat" role="note">{CAVEAT}</p>
      {data && (
        <p className="meta-text">
          Horizon: {data.horizon_days} days after each day the rule gave that label. Cost: {data.cost_bps} bps per round
          trip, entry at the sell price and exit at the buyback price.
        </p>
      )}
      {loading && <p role="status">Loading track record…</p>}
      {error && (
        <div className="banner error" role="alert">
          The track record could not load. <span className="meta-text">{error}</span>
        </div>
      )}
      {data && data.sources.length === 0 && <p className="meta-text">No sources yet.</p>}
      {data &&
        data.sources.map((src) => (
          <SourceSection
            key={src.source}
            src={src}
            name={market.bySource[src.source]?.meta.display ?? src.source}
            horizon={data.horizon_days}
            minLive={data.min_live_samples}
            phone={phone}
          />
        ))}
    </section>
  );
}

function SourceSection({
  src,
  name,
  horizon,
  minLive,
  phone,
}: {
  src: TrackRecordSource;
  name: string;
  horizon: number;
  minLive: number;
  phone?: boolean;
}) {
  const id = sectionId(src.source);
  return (
    <section id={id} className="card elev-sm track-source" aria-labelledby={`${id}-name`}>
      <h4 id={`${id}-name`} className="track-source-name">{name}</h4>
      {src.thin ? (
        <p className="meta-text">Not enough history to judge ({src.window.samples} evaluated days).</p>
      ) : (
        <>
          <p className="track-summary">
            Replayed {src.window.from} to {src.window.to} over {src.window.samples} evaluated days. Any day was followed
            by a {horizon}-day gain {pct(src.baseline.up_rate)} of the time.
          </p>
          {phone ? (
            <LabelCards src={src} />
          ) : (
            <LabelTable src={src} name={name} />
          )}
          <p className="meta-text">{EPISODE_NOTE}</p>
          <LiveCard labels={src.labels} horizon={horizon} minLive={minLive} />
        </>
      )}
    </section>
  );
}

function LabelTable({ src, name }: { src: TrackRecordSource; name: string }) {
  const scale = edgeScale(src.labels);
  return (
    <div className="track-table-wrap">
      <table className="table asset-table track-table" aria-label={`${name} track record by label`}>
        <thead>
          <tr>
            <th scope="col">Label</th>
            <th scope="col" className="num">Days</th>
            <th scope="col" className="num">Episodes</th>
            <th scope="col" className="num">Up-rate</th>
            <th scope="col" className="num">Median</th>
            <th scope="col" className="num">Mean</th>
            <th scope="col" className="num">95% CI of mean</th>
            <th scope="col" className="num">Edge vs any day</th>
            <th scope="col">Mean return vs any day</th>
          </tr>
        </thead>
        <tbody>
          {src.labels.map((label) => {
            const h = label.historical;
            if (!h) {
              return (
                <tr key={label.signal}>
                  <td><SignalTag signal={label.signal} /></td>
                  <td colSpan={8} className="meta-text">No days in this window</td>
                </tr>
              );
            }
            return (
              <tr key={label.signal}>
                <td><SignalTag signal={label.signal} /></td>
                <td className="num">
                  {h.samples}
                  {!h.sufficient && <span className="meta-text track-note">Thin sample</span>}
                </td>
                <td className="num">{h.episodes}</td>
                <td className="num">
                  {pct(h.up_rate)}
                  <span className="meta-text track-note">any day {pct(src.baseline.up_rate)}</span>
                </td>
                <td className="num">{fmtPct1(h.median)}</td>
                <td className="num">{fmtPct1(h.mean)}</td>
                <td className="num">
                  {ciText(h.mean_ci)}
                  {insideCi(h.mean_ci, src.baseline.mean) && (
                    <span className="meta-text track-note">indistinguishable from any day</span>
                  )}
                </td>
                <td className="num">
                  {fmtPct1(h.edge_mean_pct)}
                  <span className="meta-text track-note">median {fmtPct1(h.edge_median_pct)}</span>
                </td>
                <td><EdgeBar value={h.edge_mean_pct} scale={scale} /></td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function LabelCards({ src }: { src: TrackRecordSource }) {
  const scale = edgeScale(src.labels);
  return (
    <div className="track-cards">
      {src.labels.map((label) => {
        const h = label.historical;
        return (
          <div key={label.signal} className="card track-label-card">
            <div className="track-label-head">
              <SignalTag signal={label.signal} />
              <span className="meta-text">
                {h ? `${h.samples} days · ${h.episodes} episodes` : "No days in this window"}
              </span>
              {h && !h.sufficient && <span className="meta-text">Thin sample</span>}
            </div>
            {h && (
              <>
                <dl className="track-facts">
                  <dt>Up-rate</dt>
                  <dd>
                    {pct(h.up_rate)} <span className="meta-text">any day {pct(src.baseline.up_rate)}</span>
                  </dd>
                  <dt>Median</dt>
                  <dd>{fmtPct1(h.median)}</dd>
                  <dt>Mean</dt>
                  <dd>{fmtPct1(h.mean)}</dd>
                  <dt>95% CI of mean</dt>
                  <dd>
                    {ciText(h.mean_ci)}
                    {insideCi(h.mean_ci, src.baseline.mean) && (
                      <span className="meta-text track-note">indistinguishable from any day</span>
                    )}
                  </dd>
                  <dt>Edge vs any day</dt>
                  <dd>
                    {fmtPct1(h.edge_mean_pct)} <span className="meta-text">median {fmtPct1(h.edge_median_pct)}</span>
                  </dd>
                </dl>
                <span className="meta-text">Mean return vs any day</span>
                <EdgeBar value={h.edge_mean_pct} scale={scale} />
              </>
            )}
          </div>
        );
      })}
    </div>
  );
}

/** Diverging bar around a zero line. Neutral tones: the side shows direction only, not good or bad. */
function EdgeBar({ value, scale }: { value: number; scale: number }) {
  const half = Math.min(50, (Math.abs(value) / scale) * 50);
  const placement = value >= 0 ? { left: "50%", width: `${half}%` } : { right: "50%", width: `${half}%` };
  return (
    <div className="edge-bar" aria-hidden="true">
      <span className={value >= 0 ? "edge-bar-fill" : "edge-bar-fill edge-bar-fill-neg"} style={placement} />
    </div>
  );
}

function LiveCard({ labels, horizon, minLive }: { labels: TrackRecordLabel[]; horizon: number; minLive: number }) {
  const since = labels.map((l) => l.live.since).find((s) => s != null) ?? null;
  const lead = labels.reduce<TrackRecordLabel | null>(
    (best, l) => (!best || l.live.samples > best.live.samples ? l : best),
    null
  );
  const needed = lead?.live.needed ?? 0;
  const progress = lead && needed > 0 ? Math.min(100, (lead.live.samples / needed) * 100) : 0;
  return (
    <div className="card track-live">
      <span className="card-kicker">Live record</span>
      <span className="meta-text">
        {since
          ? `Recorded since ${since}. Each call is scored only against prices dated after it.`
          : "Not recorded yet."}
      </span>
      {since === null && (
        <span className="meta-text">
          Each day's signal is saved, then scored once {horizon} days of later prices exist. Nothing has closed yet.
        </span>
      )}
      {since !== null &&
        labels.map((label) => <LiveRow key={label.signal} label={label} horizon={horizon} minLive={minLive} />)}
      {since !== null && lead && needed > 0 && !lead.live.sufficient && (
        <div className="track-progress">
          <span className="meta-text">
            {lead.live.samples} of {needed} closed days for {lead.signal}
          </span>
          <div className="vote-bar">
            <div style={{ width: `${progress}%`, background: "var(--color-accent)" }} />
          </div>
        </div>
      )}
    </div>
  );
}

function LiveRow({ label, horizon, minLive }: { label: TrackRecordLabel; horizon: number; minLive: number }) {
  const live: TrackRecordLive = label.live;
  let body;
  if (!live.sufficient) {
    let collecting: string;
    if (live.samples > 0) {
      collecting = `Collecting: ${live.samples} closed ${live.samples === 1 ? "day" : "days"} so far. Results appear after ${minLive}.`;
    } else if (live.first_scorable_on) {
      collecting = `Collecting: first ${horizon}-day result on ${live.first_scorable_on}.`;
    } else {
      collecting = `No ${label.signal} call to score yet.`;
    }
    body = <span className="meta-text">{collecting}</span>;
  } else {
    const base = live.baseline;
    const upText = live.up_rate == null ? "—" : pct(live.up_rate);
    const medianText = live.median == null ? "—" : fmtPct1(live.median);
    body = (
      <span>
        {label.signal} days were followed by a {horizon}-day gain {upText} of the time
        {base && live.up_rate != null ? `, versus ${pct(base.up_rate)} for any day` : ""}. {live.samples} closed days;
        median {medianText}
        {base ? `, versus ${fmtPct1(base.median)} for any day` : ""}.
      </span>
    );
  }
  return (
    <div className="track-live-row">
      <SignalTag signal={label.signal} size="xs" />
      {body}
    </div>
  );
}
