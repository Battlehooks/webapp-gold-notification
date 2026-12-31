import { useEffect, useState } from "react";
import { marketData, type WatchlistAsset, type WatchlistHistory, type WatchlistPriceType } from "../api";
import { SignalTag } from "../components/SignalTag";
import { Term } from "../components/Tooltip";
import { UnpricedToggle } from "../components/UnpricedToggle";
import { tip } from "../tips";
import {
  formatWatchlistPrice as formatPrice,
  hasFreshWatchlistClose,
  hasFreshWatchlistQuote,
  saveFavorites,
  savedFavorites,
  splitByPrice,
  useWatchlist,
  watchlistPrices,
  watchlistRefreshMs,
} from "../useWatchlist";
import "./Watchlist.css";

const categories: Record<string, string> = {
  crypto: "Spot crypto",
  "digital-gold": "Digital gold",
  "idx-stocks": "Indonesian stocks",
  "us-stocks": "US stocks",
  "us-etfs": "US ETFs",
  "mutual-funds": "Mutual funds",
};
const priceTypes: Record<WatchlistPriceType, string> = {
  close: "Daily close",
  nav: "NAV",
  indicative: "Indicative price",
  midpoint: "Midpoint",
  "purchase-close": "Daily purchase price",
};
const dateFormat = new Intl.DateTimeFormat("en-GB", {
  day: "numeric", month: "short", year: "numeric", timeZone: "UTC",
});
const formatDate = (date: string) => dateFormat.format(new Date(date));
const timeFormat = new Intl.DateTimeFormat("en-GB", {
  hour: "2-digit", minute: "2-digit", timeZone: "Asia/Jakarta",
});
const formatTime = (stamp: string) => timeFormat.format(new Date(stamp));
const quoteDateFormat = new Intl.DateTimeFormat("en-GB", {
  day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Jakarta",
});
const formatQuoteDate = (stamp: string) => quoteDateFormat.format(new Date(stamp));
const detailPath = (asset: WatchlistAsset) => `#/watchlist/${asset.id}`;

function Star({ asset, favorite, toggle }: { asset: WatchlistAsset; favorite: boolean; toggle: () => void }) {
  return (
    <button type="button" className="watchlist-star" aria-pressed={favorite}
      aria-label={`Favorite ${asset.symbol}`} onClick={toggle} {...tip("watch.star")}>
      <i className={favorite ? "ph-fill ph-star" : "ph ph-star"} aria-hidden="true" />
    </button>
  );
}

function AssetRow({ asset, favorite, toggle }: { asset: WatchlistAsset; favorite: boolean; toggle: () => void }) {
  const { quote, latest } = watchlistPrices(asset);
  return (
    <li>
      <a href={detailPath(asset)} className="watchlist-row">
        <span className="watchlist-name">
          <strong>{asset.symbol}</strong>
          <span>{asset.name}</span>
          <span className="watchlist-meta">{categories[asset.category]}</span>
        </span>
        <span className="watchlist-quote">
          {quote ? <>
            <strong>{formatPrice(quote.last, asset)}</strong>
            <span className="watchlist-meta">{asset.quote_provider} · {formatQuoteDate(quote.sampled_at)} WIB</span>
          </> : latest ? <>
            <strong>{formatPrice(latest.value, asset)}</strong>
            <span className="watchlist-meta">{latest.provider} · {formatDate(latest.session_date)}</span>
          </> : <span className="watchlist-meta">Price unavailable</span>}
        </span>
        <SignalTag signal={quote || latest ? asset.signal?.signal : undefined} inert />
      </a>
      <Star asset={asset} favorite={favorite} toggle={toggle} />
    </li>
  );
}

export function Watchlist({ assetId }: { assetId?: string }) {
  const { assets, error, retry } = useWatchlist();
  const [favorites, setFavorites] = useState(savedFavorites);
  // Unpriced ids listed above the toggle. Starring or un-starring never moves a row
  // on screen (that would drop keyboard focus); collapsing the list picks up new stars.
  const [pinned, setPinned] = useState(savedFavorites);
  const [unpricedOpen, setUnpricedOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState("");
  const [onlyFavorites, setOnlyFavorites] = useState(false);

  const needle = query.trim().toLowerCase();
  const filtering = !!needle || !!category || onlyFavorites;

  function toggleFavorite(id: string) {
    const next = favorites.includes(id) ? favorites.filter((item) => item !== id) : [...favorites, id];
    setFavorites(next);
    saveFavorites(next);
    if (filtering || !unpricedOpen) setPinned((ids) => [...ids, ...next]);
  }

  function toggleUnpriced() {
    setPinned((ids) => [...ids, ...favorites]);
    setUnpricedOpen((open) => !open);
  }

  const filtered = assets?.filter((asset) => (
    (!category || asset.category === category) &&
    (!onlyFavorites || favorites.includes(asset.id)) &&
    `${asset.symbol} ${asset.name}`.toLowerCase().includes(needle)
  ));
  const split = filtered && splitByPrice(filtered, filtering ? [] : pinned);
  const selected = assets?.find((asset) => asset.id === assetId);
  const renderRow = (asset: WatchlistAsset) => (
    <AssetRow key={asset.id} asset={asset} favorite={favorites.includes(asset.id)}
      toggle={() => toggleFavorite(asset.id)} />
  );

  return (
    <main className="watchlist">
      {(!assetId || !selected) && <h1>Pluang watchlist</h1>}
      {error ? (
        <div className="watchlist-state">
          <p role="alert">The watchlist could not load.</p>
          <button type="button" className="btn btn-secondary" onClick={retry} {...tip("retry")}>Retry</button>
        </div>
      ) : !assets ? <p role="status">Loading assets…</p> : assetId ? (
        selected ? <Detail key={selected.id} asset={selected} favorite={favorites.includes(selected.id)}
          toggle={() => toggleFavorite(selected.id)} /> :
          <p>Asset unavailable. <a href="#/watchlist">Back to watchlist</a></p>
      ) : (
        <>
          <div className="watchlist-filters">
            <label {...tip("watch.search")}>
              Search assets
              <input type="search" value={query} placeholder="Name or ticker"
                onChange={(event) => setQuery(event.target.value)} />
            </label>
            <label {...tip("watch.category")}>
              Asset class
              <select value={category} onChange={(event) => setCategory(event.target.value)}>
                <option value="">All asset classes</option>
                {Object.entries(categories).map(([id, name]) => <option value={id} key={id}>{name}</option>)}
              </select>
            </label>
            <label className="watchlist-check" {...tip("watch.favoritesOnly")}>
              <input type="checkbox" checked={onlyFavorites} onChange={(event) => setOnlyFavorites(event.target.checked)} />
              Favorites only
            </label>
          </div>
          {filtered?.length && split ? (
            <ul className="card watchlist-list">
              {split.shown.map(renderRow)}
              {!filtering && split.unpriced.length > 0 && (
                <li>
                  <UnpricedToggle count={split.unpriced.length} open={unpricedOpen}
                    onToggle={toggleUnpriced} />
                </li>
              )}
              {(filtering || unpricedOpen) && split.unpriced.map(renderRow)}
            </ul>
          ) : <p role="status">{onlyFavorites && !favorites.length ? "Star an asset to save it here." : "No matching assets."}</p>}
        </>
      )}
    </main>
  );
}

function Detail({ asset, favorite, toggle }: { asset: WatchlistAsset; favorite: boolean; toggle: () => void }) {
  const [history, setHistory] = useState<WatchlistHistory>();
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [range, setRange] = useState<"intraday" | "daily">();
  useEffect(() => {
    const controller = new AbortController();
    const refresh = () => {
      void marketData.watchlistHistory(asset.id, controller.signal).then((data) => {
        if (controller.signal.aborted) return;
        setHistory(data);
        setError(false);
      }).catch(() => {
        if (!controller.signal.aborted) setError(true);
      });
    };
    refresh();
    const timer = window.setInterval(refresh, watchlistRefreshMs);
    return () => {
      controller.abort();
      window.clearInterval(timer);
    };
  }, [asset.id, attempt]);

  const latestPoint = history?.points.at(-1);
  const last = hasFreshWatchlistClose(latestPoint?.session_date, asset.category) ? latestPoint : undefined;
  const { quote, latest } = watchlistPrices(asset);
  const signal = quote || latest ? asset.signal : null;
  const hasIntraday = hasFreshWatchlistQuote(history?.intraday?.at(-1));
  const showIntraday = hasIntraday && (range !== "daily" || !last);
  return (
    <>
      <a className="watchlist-back" href="#/watchlist" {...tip("nav.watchlist")}>← Watchlist</a>
      <div className="watchlist-detail-head">
        <div>
          <h1>{asset.name}</h1>
          <p className="watchlist-meta">{asset.symbol} · {categories[asset.category]}</p>
        </div>
        <Star asset={asset} favorite={favorite} toggle={toggle} />
      </div>
      <section className="card watchlist-detail" aria-label="Signal">
        <SignalTag signal={signal?.signal} size="md" />
        {signal && <>
          <p>{signal.reasons.join("; ")}.</p>
          <p className="watchlist-meta">
            From {signal.days_of_data} daily prices. A fixed rule reading past prices, not advice.
          </p>
        </>}
      </section>
      <section className="card watchlist-detail" aria-label="Price history">
        {error ? (
          <div className="watchlist-state">
            <p role="alert">Price history could not load.</p>
            <button type="button" className="btn btn-secondary" onClick={() => {
              setError(false);
              setAttempt((value) => value + 1);
            }} {...tip("retry")}>Retry</button>
          </div>
        ) : !history ? <p role="status">Loading price history…</p> : quote || last || hasIntraday ? (
          <>
            {quote ? (
              <>
                <h2>{formatPrice(quote.last, asset)}</h2>
                <p className="watchlist-meta">{asset.quote_provider} · Last price · {asset.currency} per {asset.unit}</p>
                <p className="watchlist-meta">Sampled {formatQuoteDate(quote.sampled_at)} WIB</p>
              </>
            ) : last && (
              <>
                <h2>{formatPrice(last.value, asset)}</h2>
                <p className="watchlist-meta">
                  {history.provider} · {history.price_type && <Term id={`price.${history.price_type}`}>{priceTypes[history.price_type]}</Term>} · {asset.currency} per {asset.unit}
                </p>
                <p className="watchlist-meta">As of {formatDate(last.session_date)}</p>
              </>
            )}
            {hasIntraday && last && <div className="watchlist-ranges" aria-label="Chart range" role="group">
              <button type="button" className="btn btn-secondary" aria-pressed={showIntraday}
                onClick={() => setRange("intraday")} {...tip("watch.intraday")}>2 hours</button>
              <button type="button" className="btn btn-secondary" aria-pressed={!showIntraday}
                onClick={() => setRange("daily")} {...tip("watch.daily")}>90 days</button>
            </div>}
            {showIntraday ? <PriceHistory asset={asset} intraday points={history.intraday.map((point) =>
              ({ stamp: point.sampled_at, value: point.last }))} /> : last ? (
              <>
                {quote && <p className="watchlist-meta">
                  {history.provider} · {history.price_type && <Term id={`price.${history.price_type}`}>{priceTypes[history.price_type]}</Term>}
                </p>}
                <PriceHistory asset={asset} points={history.points.map((point) =>
                  ({ stamp: point.session_date, value: point.value }))} />
              </>
            ) : <p className="watchlist-meta">Price history unavailable</p>}
          </>
        ) : <p>Recent price data unavailable.</p>}
      </section>
      <a className="watchlist-pluang" href={asset.listing_url} target="_blank" rel="noreferrer" {...tip("watch.pluang")}>View listing on Pluang ↗</a>
    </>
  );
}

function PriceHistory({ asset, points, intraday = false }: {
  asset: WatchlistAsset;
  points: { stamp: string; value: number }[];
  intraday?: boolean;
}) {
  const values = points.map((point) => point.value);
  const interval = intraday ? 60_000 : 86_400_000;
  const stamps = points.map((point) => Date.parse(point.stamp) / interval);
  const label = intraday ? (stamp: string) => `${formatTime(stamp)} WIB` : formatDate;
  const min = Math.min(...values);
  const range = Math.max(...values) - min;
  const span = stamps[stamps.length - 1] - stamps[0];
  const coordinates = points.map((point, index) => ({
    x: span ? 8 + ((stamps[index] - stamps[0]) / span) * 584 : 300,
    y: range ? 152 - ((point.value - min) / range) * 144 : 80,
  }));
  const line = coordinates.map(({ x, y }, index) =>
    `${index && stamps[index] - stamps[index - 1] === 1 ? "L" : "M"}${x} ${y}`).join(" ");

  return (
    <>
      <svg className="watchlist-chart" viewBox="0 0 600 160" preserveAspectRatio="none" aria-hidden="true">
        <path d={line} fill="none" stroke="currentColor" strokeWidth="2" vectorEffect="non-scaling-stroke" />
        {coordinates.map(({ x, y }, index) => <circle key={points[index].stamp} cx={x} cy={y} r="2" fill="currentColor" />)}
      </svg>
      <div className="watchlist-axis watchlist-meta">
        <span>{label(points[0].stamp)}</span>
        {points.length > 1 && <span>{label(points[points.length - 1].stamp)}</span>}
      </div>
      <details>
        <summary {...tip("watch.values")}>{intraday ? "Minute quotes" : "Daily observations"} ({points.length})</summary>
        <table className="table">
          <thead><tr><th scope="col">{intraday ? "Sample time" : "Session date"}</th><th scope="col">{asset.currency} per {asset.unit}</th></tr></thead>
          <tbody>
            {points.slice().reverse().map((point) => (
              <tr key={point.stamp}><td>{label(point.stamp)}</td><td>{formatPrice(point.value, asset)}</td></tr>
            ))}
          </tbody>
        </table>
      </details>
    </>
  );
}
