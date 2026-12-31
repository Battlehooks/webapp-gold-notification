import { useRef, useState } from "react";
import { agentEnabled } from "../api";
import { useApp } from "../appContext";
import { AreaChart } from "../components/AreaChart";
import { AskThread } from "../components/AskPanel";
import { AssetListRow, ChangeList, HoldingsEmpty, HoldingTile } from "../components/Pieces";
import { Term } from "../components/Tooltip";
import { WatchlistAssetRows } from "../components/WatchlistAssetRows";
import { fmtJakarta, fmtJakartaTime, fmtPctOrDash, fmtRp } from "../format";
import { latestRunTime, OVERVIEW_CHIPS } from "../model";
import { changeColor } from "../signal";
import { tip, type TipId } from "../tips";
import { groupLabel, groupShort } from "../useMarket";
import { useChanges, usePortfolio } from "../usePortfolio";
import { go, type Route } from "../useRoute";
import { AssetDetail } from "./AssetDetail";
import { TrackRecord } from "./TrackRecord";
import { Watchlist } from "./Watchlist";

type Tab = "home" | "assets" | "ask" | "watchlist";
const TABS: [Tab, string, string, TipId][] = [
  ["home", "Home", "ph-house", "nav.overview"],
  ["assets", "Assets", "ph-list-bullets", "nav.assets"],
  ["watchlist", "Watchlist", "ph-star", "nav.watchlist"],
  ["ask", "Ask", "ph-sparkle", "nav.ask"],
];

export function Phone({ route }: { route: Route }) {
  // Which tab a detail screen was opened from, for Back and the tab highlight.
  const lastTab = useRef<Tab>("home");
  if (route.page === "home" || route.page === "assets" || route.page === "ask" || route.page === "watchlist") {
    lastTab.current = route.page;
  }
  const active = lastTab.current;

  return (
    <div className="phone">
      <div className="phone-body">
        {route.page === "asset" ? (
          <AssetDetail source={route.source} phone onBack={() => go(lastTab.current === "home" ? "/" : `/${lastTab.current}`)} />
        ) : route.page === "assets" ? (
          <PhoneAssets />
        ) : route.page === "watchlist" ? (
          <Watchlist assetId={route.assetId} />
        ) : route.page === "track-record" ? (
          <TrackRecord
            source={route.source}
            phone
            onBack={() => go(lastTab.current === "home" ? "/" : `/${lastTab.current}`)}
          />
        ) : route.page === "ask" ? (
          <>
            <span className="phone-title">
              <i className="ph ph-sparkle" style={{ color: "var(--color-accent)" }} />
              Ask
            </span>
            <AskThread chips={OVERVIEW_CHIPS} phone />
          </>
        ) : (
          <PhoneHome />
        )}
      </div>
      <nav className="phone-tabs">
        {TABS.map(([k, label, icon, id]) => (
          <button
            key={k}
            onClick={() => go(k === "home" ? "/" : `/${k}`)}
            style={{ color: active === k ? "var(--color-accent)" : "var(--color-neutral-400)" }}
            aria-current={active === k ? "page" : undefined}
            {...tip(id)}
          >
            <i className={`ph ${icon}`} aria-hidden="true" />
            {label}
          </button>
        ))}
      </nav>
    </div>
  );
}

function PhoneHome() {
  const { market, positions, held, openHoldings, openAlerts, openAccount, signedIn } = useApp();
  const pf = usePortfolio();
  const changes = useChanges();
  const [briefOpen, setBriefOpen] = useState(false);
  const updated = latestRunTime(market.runs);

  // Lead with a group that has narration; empty ones go behind the fold.
  const briefs = market.groups
    .map((g) => ({ g, run: market.runs[g]?.[0] }))
    .sort((a, b) => Number(!!b.run?.reasoning?.overview) - Number(!!a.run?.reasoning?.overview));
  const [lead, ...rest] = briefs;
  const nonWait = market.assets.filter((a) => a.stats && a.stats.signal !== "WAIT");
  const watch = nonWait.length ? nonWait : market.assets;
  const canCompare = Object.values(market.runs).some((r) => r.length >= 2);

  return (
    <>
      <div className="phone-header">
        <div className="phone-brand-group">
          <span className="phone-brand">
            <i className="ph ph-coins" style={{ color: "var(--color-accent)" }} />
            gold-notification
          </span>
          {updated && <span className="meta-text"><Term id="nav.updated">{fmtJakarta(updated)}</Term></span>}
        </div>
        <button className="btn btn-secondary phone-account" onClick={openAccount} {...tip(signedIn ? "nav.account" : "nav.signIn")}>
          {signedIn ? "Account" : "Sign in"}
        </button>
      </div>

      {positions.length === 0 ? (
        <HoldingsEmpty />
      ) : (
        <>
          <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
            <span style={{ fontSize: 12, color: "var(--color-neutral-400)" }}>My holdings</span>
            <span className="phone-total">{fmtRp(pf.total)}</span>
            <span style={{ fontSize: 13, color: changeColor(pf.d7) }}>{fmtPctOrDash(pf.d7)} · <Term id="holdings.change7d">7d</Term></span>
          </div>
          {pf.series.length > 1 && <AreaChart values={pf.series} height={64} />}
        </>
      )}

      <div className="card phone-brief">
        <button className="phone-brief-toggle" onClick={() => setBriefOpen((o) => !o)} aria-expanded={briefOpen} {...tip("brief.toggle")}>
          <span className="card-kicker" style={{ display: "flex", alignItems: "center", gap: 6 }}>
            <i className="ph ph-sparkle" />
            Today's brief
          </span>
          <i className={`ph ${briefOpen ? "ph-caret-up" : "ph-caret-down"}`} style={{ color: "var(--color-neutral-400)" }} />
        </button>
        {lead && <BriefText g={lead.g} lead />}
        {briefOpen && (
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {rest.map(({ g }) => (
              <BriefText key={g} g={g} />
            ))}
            <span className="section-label" style={{ fontSize: 10, marginTop: 4 }}>
              <Term id="brief.changes">Since the previous run</Term>
            </span>
            {!canCompare ? (
              <span className="meta-text">No earlier run to compare yet.</span>
            ) : changes.length === 0 ? (
              <span className="meta-text">Nothing changed between the last two runs.</span>
            ) : (
              <ChangeList changes={changes} compact />
            )}
          </div>
        )}
        <span className="meta-text" style={{ fontSize: 11 }}>
          {briefOpen
            ? "Not financial advice — personal reference only."
            : `+${rest.length} group ${rest.length === 1 ? "summary" : "summaries"} · ${changes.length} change${changes.length === 1 ? "" : "s"} since last run`}
        </span>
      </div>

      {positions.length > 0 && (
        <>
          <div className="holding-strip">
            {positions.map((p) => (
              <HoldingTile key={p.holding.source} p={p} phone />
            ))}
          </div>
          <div style={{ marginTop: -6 }}>
            <button className="btn btn-ghost" style={{ fontSize: 13 }} onClick={openHoldings} {...tip("holdings.edit")}>
              <i className="ph ph-pencil-simple" />
              Edit holdings
            </button>
          </div>
        </>
      )}

      <div className="phone-section-head">
        <span style={{ fontWeight: 500 }}><Term id="signal.watch">Signals to watch</Term></span>
        <button className="btn btn-ghost" style={{ fontSize: 13 }} onClick={() => go("/assets")} {...tip("nav.assets")}>
          See all
        </button>
      </div>
      <div style={{ display: "flex", flexDirection: "column" }}>
        {watch.map((a) => (
          <AssetListRow key={a.source} a={a} owned={held.has(a.source)} />
        ))}
      </div>
      {market.error && <div className="banner error">{market.error}</div>}

      <div className="phone-links">
        {!signedIn && (
          <button className="btn btn-ghost" onClick={openAlerts} {...tip("nav.alerts")}>Alerts</button>
        )}
        <a href="#/track-record" {...tip("nav.trackRecord")}>Track record</a>
        {agentEnabled && <a href="#/agent">Agent</a>}
      </div>
    </>
  );
}

function BriefText({ g, lead }: { g: string; lead?: boolean }) {
  const { market } = useApp();
  const run = market.runs[g]?.[0];
  const text = run?.reasoning?.overview;
  const label = `${groupLabel(g)} · ${run ? fmtJakartaTime(run.created_at) : "no run yet"}`;
  if (!text) {
    return (
      <span style={{ fontSize: 13, color: "var(--color-neutral-400)" }}>{label} — no narration yet.</span>
    );
  }
  if (lead) return <span style={{ fontSize: 14, lineHeight: 1.45 }}>{text}</span>;
  return (
    <span style={{ fontSize: 13, lineHeight: 1.45, color: "var(--color-neutral-300)" }}>
      <span className="meta-text">{label} — </span>
      {text}
    </span>
  );
}

function PhoneAssets() {
  const { market, held } = useApp();
  const [group, setGroup] = useState("");
  const groups: [string, string, TipId][] = [
    ["", "All", "filter.all"],
    ...market.groups.map((g): [string, string, TipId] => [g, groupShort(g), "filter.group"]),
    ["pluang", "Pluang", "filter.pluang"],
  ];
  return (
    <>
      <span className="phone-title">All assets</span>
      <div className="seg phone-asset-filters">
        {groups.map(([g, label, id]) => (
          <label key={g} className="seg-opt" {...tip(id)}>
            <input type="radio" name="grp-ph" checked={g === group} onChange={() => setGroup(g)} />
            {label}
          </label>
        ))}
      </div>
      <div style={{ display: "flex", flexDirection: "column" }}>
        {market.assets
          .filter((a) => !group || a.group === group)
          .map((a) => (
            <AssetListRow key={a.source} a={a} owned={held.has(a.source)} />
          ))}
        {(!group || group === "pluang") && <WatchlistAssetRows phone />}
      </div>
    </>
  );
}
