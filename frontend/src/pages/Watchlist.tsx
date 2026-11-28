import { useEffect, useState } from "react";
import { marketData, type WatchlistAsset, type WatchlistHistory, type WatchlistPriceType } from "../api";
import "./Watchlist.css";

const savedKey = "pluang-watchlist-favorites";
const refreshMs = 60_000;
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

function formatPrice(value: number, asset: WatchlistAsset) {
  return new Intl.NumberFormat(asset.currency === "IDR" ? "id-ID" : "en-US", {
    style: "currency",
    currency: asset.currency,
    minimumFractionDigits: asset.currency === "IDR" ? 0 : 2,
    maximumFractionDigits: 4,
  }).format(value);
}

function savedFavorites(): string[] {
  try {
    const stored: unknown = JSON.parse(localStorage.getItem(savedKey) ?? "[]");
    return Array.isArray(stored) ? stored.filter((id): id is string => typeof id === "string") : [];
  } catch {
    return [];
  }
}

function Star({ asset, favorite, toggle }: { asset: WatchlistAsset; favorite: boolean; toggle: () => void }) {
  return (
    <button type="button" className="watchlist-star" aria-pressed={favorite}
      aria-label={`Favorite ${asset.symbol}`} onClick={toggle}>
      <i className={favorite ? "ph-fill ph-star" : "ph ph-star"} aria-hidden="true" />
    </button>
  );
}

export function Watchlist({ assetId }: { assetId?: string }) {
  const [assets, setAssets] = useState<WatchlistAsset[]>();
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [favorites, setFavorites] = useState(savedFavorites);
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState("");
  const [onlyFavorites, setOnlyFavorites] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    const refresh = () => {
      void marketData.watchlist(controller.signal).then(({ assets }) => {
        if (controller.signal.aborted) return;
        setAssets(assets);
        setError(false);
      }).catch(() => {
        if (!controller.signal.aborted) setError(true);
      });
    };
    refresh();
    const timer = window.setInterval(refresh, refreshMs);
    return () => {
      controller.abort();
      window.clearInterval(timer);
    };
  }, [attempt]);

  function toggleFavorite(id: string) {
    const next = favorites.includes(id) ? favorites.filter((item) => item !== id) : [...favorites, id];
    setFavorites(next);
    try {
      localStorage.setItem(savedKey, JSON.stringify(next));
    } catch {
      // Favorites remain usable for this visit when storage is disabled.
    }
  }

  const needle = query.trim().toLowerCase();
  const filtered = assets?.filter((asset) => (
    (!category || asset.category === category) &&
    (!onlyFavorites || favorites.includes(asset.id)) &&
    `${asset.symbol} ${asset.name}`.toLowerCase().includes(needle)
  ));
  const selected = assets?.find((asset) => asset.id === assetId);

  return (
    <main className="watchlist">
      {(!assetId || !selected) && <h1>Pluang watchlist</h1>}
      {error ? (
        <div className="watchlist-state">
          <p role="alert">The watchlist could not load.</p>
          <button type="button" className="btn btn-secondary" onClick={() => {
            setError(false);
            setAttempt((value) => value + 1);
          }}>Retry</button>
        </div>
      ) : !assets ? <p role="status">Loading assets…</p> : assetId ? (
        selected ? <Detail key={selected.id} asset={selected} favorite={favorites.includes(selected.id)}
          toggle={() => toggleFavorite(selected.id)} /> :
          <p>Asset unavailable. <a href="#/watchlist">Back to watchlist</a></p>
      ) : (
        <>
          <div className="watchlist-filters">
            <label>
              Search assets
              <input type="search" value={query} placeholder="Name or ticker"
                onChange={(event) => setQuery(event.target.value)} />
            </label>
            <label>
              Asset class
              <select value={category} onChange={(event) => setCategory(event.target.value)}>
                <option value="">All asset classes</option>
                {Object.entries(categories).map(([id, name]) => <option value={id} key={id}>{name}</option>)}
              </select>
            </label>
            <label className="watchlist-check">
              <input type="checkbox" checked={onlyFavorites} onChange={(event) => setOnlyFavorites(event.target.checked)} />
              Favorites only
            </label>
          </div>
          {filtered?.length ? (
            <ul className="card watchlist-list">
              {filtered.map((asset) => (
                <li key={asset.id}>
                  <a href={detailPath(asset)} className="watchlist-row">
                    <span className="watchlist-name">
                      <strong>{asset.symbol}</strong>
                      <span>{asset.name}</span>
                      <span className="watchlist-meta">{categories[asset.category]}</span>
                    </span>
                    <span className="watchlist-quote">
                      {asset.quote ? <>
                        <strong>{formatPrice(asset.quote.last, asset)}</strong>
                        <span className="watchlist-meta">Indodax · {formatQuoteDate(asset.quote.sampled_at)} WIB</span>
                      </> : asset.latest ? <>
                        <strong>{formatPrice(asset.latest.value, asset)}</strong>
                        <span className="watchlist-meta">{asset.latest.provider} · {formatDate(asset.latest.session_date)}</span>
                      </> : <span className="watchlist-meta">History pending</span>}
                    </span>
                  </a>
                  <Star asset={asset} favorite={favorites.includes(asset.id)} toggle={() => toggleFavorite(asset.id)} />
                </li>
              ))}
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
    const timer = window.setInterval(refresh, refreshMs);
    return () => {
      controller.abort();
      window.clearInterval(timer);
    };
  }, [asset.id, attempt]);

  const last = history?.points.at(-1);
  const quote = asset.quote;
  const hasIntraday = !!history?.intraday?.length;
  const showIntraday = hasIntraday && range !== "daily";
  return (
    <>
      <a className="watchlist-back" href="#/watchlist">← Watchlist</a>
      <div className="watchlist-detail-head">
        <div>
          <h1>{asset.name}</h1>
          <p className="watchlist-meta">{asset.symbol} · {categories[asset.category]}</p>
        </div>
        <Star asset={asset} favorite={favorite} toggle={toggle} />
      </div>
      <section className="card watchlist-detail" aria-label="Price history">
        {error ? (
          <div className="watchlist-state">
            <p role="alert">Price history could not load.</p>
            <button type="button" className="btn btn-secondary" onClick={() => {
              setError(false);
              setAttempt((value) => value + 1);
            }}>Retry</button>
          </div>
        ) : !history ? <p role="status">Loading price history…</p> : quote || last ? (
          <>
            {quote ? (
              <>
                <h2>{formatPrice(quote.last, asset)}</h2>
                <p className="watchlist-meta">Indodax · Last trade · {asset.currency} per {asset.unit}</p>
                <p className="watchlist-meta">Sampled {formatQuoteDate(quote.sampled_at)} WIB</p>
              </>
            ) : last && (
              <>
                <h2>{formatPrice(last.value, asset)}</h2>
                <p className="watchlist-meta">
                  {history.provider} · {history.price_type && priceTypes[history.price_type]} · {asset.currency} per {asset.unit}
                </p>
                <p className="watchlist-meta">As of {formatDate(last.session_date)}</p>
              </>
            )}
            {quote && <div className="watchlist-ranges" aria-label="Chart range" role="group">
              <button type="button" className="btn btn-secondary" aria-pressed={showIntraday}
                onClick={() => setRange("intraday")} disabled={!hasIntraday}>2 hours</button>
              <button type="button" className="btn btn-secondary" aria-pressed={!showIntraday}
                onClick={() => setRange("daily")}>90 days</button>
            </div>}
            {showIntraday ? <PriceHistory asset={asset} intraday points={history.intraday.map((point) =>
              ({ stamp: point.sampled_at, value: point.last }))} /> : last ? (
              <>
                {quote && <p className="watchlist-meta">
                  {history.provider} · {history.price_type && priceTypes[history.price_type]}
                </p>}
                <PriceHistory asset={asset} points={history.points.map((point) =>
                  ({ stamp: point.session_date, value: point.value }))} />
              </>
            ) : <p className="watchlist-meta">Daily history pending</p>}
          </>
        ) : <p>{history.provider ? "No observations in the last 90 days." : "History pending"}</p>}
      </section>
      <a className="watchlist-pluang" href={asset.listing_url} target="_blank" rel="noreferrer">View listing on Pluang ↗</a>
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
        <summary>{intraday ? "Minute quotes" : "Daily observations"} ({points.length})</summary>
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
