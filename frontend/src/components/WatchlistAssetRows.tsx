import { useEffect, useState } from "react";
import { marketData, type WatchlistAsset, type WatchlistHistory } from "../api";
import { fmtJakarta, fmtPctOrDash } from "../format";
import { changeColor } from "../signal";
import { tip } from "../tips";
import { formatWatchlistPrice, savedFavorites, splitByPrice, useWatchlist, watchlistPrices } from "../useWatchlist";
import { SignalTag } from "./SignalTag";
import { Sparkline } from "./Sparkline";
import { UnpricedToggle } from "./UnpricedToggle";

const sessionDate = new Intl.DateTimeFormat("en-GB", {
  day: "numeric", month: "short", timeZone: "UTC",
});
const dayMs = 86_400_000;

export function WatchlistAssetRows({ phone = false }: { phone?: boolean }) {
  const { assets, error, retry } = useWatchlist();
  const [favorites] = useState(savedFavorites);
  const [open, setOpen] = useState(false);
  const { shown, unpriced } = assets ? splitByPrice(assets, favorites) : { shown: [], unpriced: [] };
  const row = (asset: WatchlistAsset) => <WatchlistAssetRow key={asset.id} asset={asset} phone={phone} />;
  const toggle = <UnpricedToggle count={unpriced.length} open={open} onToggle={() => setOpen((value) => !value)} />;
  const state = error ? (
    <div className="overview-assets-status" role="alert">
      Pluang assets could not load.
      <button type="button" className="btn btn-secondary" onClick={retry} {...tip("retry")}>Retry</button>
    </div>
  ) : !assets ? <p role="status">Loading Pluang assets…</p>
    : assets.length === 0 ? <p role="status">No Pluang assets available.</p> : null;

  return (
    <>
      {state && (phone ? state : <tr><td colSpan={6}>{state}</td></tr>)}
      {shown.map(row)}
      {unpriced.length > 0 && (phone ? toggle : <tr><td colSpan={6}>{toggle}</td></tr>)}
      {open && unpriced.map(row)}
    </>
  );
}

function WatchlistAssetRow({ asset, phone }: { asset: WatchlistAsset; phone: boolean }) {
  const [history, setHistory] = useState<WatchlistHistory>();
  const { latest, quote } = watchlistPrices(asset);
  const lastSession = latest?.session_date;
  const lastValue = latest?.value;
  const provider = latest?.provider;
  const priceType = latest?.price_type;
  useEffect(() => {
    if (!lastSession) return;
    const controller = new AbortController();
    void marketData.watchlistHistory(asset.id, controller.signal, 30).then((data) => {
      if (!controller.signal.aborted) setHistory(data);
    }).catch(() => {});
    return () => controller.abort();
  }, [asset.id, lastSession, lastValue, provider, priceType]);

  const lastPoint = history?.points.at(-1);
  const points = history?.provider === provider && history?.price_type === priceType
    && lastPoint?.session_date === lastSession && lastPoint?.value === lastValue ? history?.points : undefined;
  const last = points ? lastPoint : undefined;
  const lastDay = last ? Date.parse(last.session_date) : 0;
  const comparisonDay = lastDay - 7 * dayMs;
  const maxGap = asset.category === "crypto" ? 0 : 3 * dayMs;
  const base = points?.findLast((point) => {
    const date = Date.parse(point.session_date);
    return date <= comparisonDay && comparisonDay - date <= maxGap;
  });
  const d7 = last && base && base.value > 0
    ? (last.value / base.value - 1) * 100 : undefined;
  const price = quote?.last ?? latest?.value;
  const updated = quote ? fmtJakarta(new Date(quote.sampled_at)) : lastSession
    ? sessionDate.format(new Date(lastSession)) : null;
  const source = quote ? asset.quote_provider : provider;
  const href = `#/watchlist/${asset.id}`;
  const label = <>{asset.symbol}<span className="meta-text overview-asset-name">{asset.name}</span></>;
  const amount = price == null ? <span className="meta-text">Price unavailable</span> : formatWatchlistPrice(price, asset);
  const trend = points && points.length > 1 && <Sparkline values={points.map((p) => p.value)} />;
  // A signal read from an outdated price would mislead, so it goes when the price does.
  const signal = price == null ? undefined : asset.signal?.signal;
  const change = d7 != null && <span style={{ color: changeColor(d7) }}>{fmtPctOrDash(d7)}</span>;

  if (phone) {
    return (
      <a className="asset-list-row overview-watchlist-phone" href={href}>
        <span className="asset-list-main">
          <span className="asset-list-name">{label}</span>
          <span className="asset-list-price">{amount}</span>
          {updated && <span className="meta-text">{source} · {updated}</span>}
        </span>
        <span className="overview-watchlist-metrics">
          <SignalTag signal={signal} inert />
          {change && <span>{change} <span className="meta-text">7d</span></span>}
          {trend && <span>{trend} <span className="meta-text">30d</span></span>}
        </span>
      </a>
    );
  }

  return (
    <tr>
      <td><a className="asset-link" href={href}>{label}</a></td>
      <td className="num">{amount}</td>
      <td className="num">{change}</td>
      <td>{trend}</td>
      <td><SignalTag signal={signal} /></td>
      <td className="meta-text">{updated && <>{updated}<br />{source}</>}</td>
    </tr>
  );
}
