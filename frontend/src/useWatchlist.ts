import { useEffect, useState } from "react";
import { marketData, type WatchlistAsset, type WatchlistQuote } from "./api";

export const watchlistRefreshMs = 60_000;
const dayMs = 86_400_000;
const quoteMaxAgeMs = 15 * watchlistRefreshMs;

export function hasFreshWatchlistQuote(quote: WatchlistQuote | null | undefined) {
  return !!quote && Date.parse(quote.sampled_at) >= Date.now() - quoteMaxAgeMs;
}

export function hasFreshWatchlistClose(session: string | undefined, category: string) {
  const maxAgeDays = category === "crypto" ? 3 : 6;
  return !!session && Date.parse(session) >= Date.now() - maxAgeDays * dayMs;
}

export function watchlistPrices(asset: WatchlistAsset) {
  return {
    quote: hasFreshWatchlistQuote(asset.quote) ? asset.quote : null,
    latest: hasFreshWatchlistClose(asset.latest?.session_date, asset.category) ? asset.latest : null,
  };
}

export function splitByPrice(assets: WatchlistAsset[], keep: string[]) {
  const priced: WatchlistAsset[] = [];
  const kept: WatchlistAsset[] = [];
  const unpriced: WatchlistAsset[] = [];
  for (const asset of assets) {
    const { quote, latest } = watchlistPrices(asset);
    if (quote || latest) priced.push(asset);
    else if (keep.includes(asset.id)) kept.push(asset);
    else unpriced.push(asset);
  }
  return { shown: [...priced, ...kept], unpriced };
}

const savedKey = "pluang-watchlist-favorites";

export function savedFavorites(): string[] {
  try {
    const stored: unknown = JSON.parse(localStorage.getItem(savedKey) ?? "[]");
    return Array.isArray(stored) ? stored.filter((id): id is string => typeof id === "string") : [];
  } catch {
    return [];
  }
}

export function saveFavorites(ids: string[]) {
  try {
    localStorage.setItem(savedKey, JSON.stringify(ids));
  } catch {
    // Favorites remain usable for this visit when storage is disabled.
  }
}

export function useWatchlist() {
  const [assets, setAssets] = useState<WatchlistAsset[]>();
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);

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
    const timer = window.setInterval(refresh, watchlistRefreshMs);
    return () => {
      controller.abort();
      window.clearInterval(timer);
    };
  }, [attempt]);

  function retry() {
    setError(false);
    setAttempt((value) => value + 1);
  }

  return { assets, error, retry };
}

export function formatWatchlistPrice(value: number, asset: WatchlistAsset) {
  return new Intl.NumberFormat(asset.currency === "IDR" ? "id-ID" : "en-US", {
    style: "currency",
    currency: asset.currency,
    minimumFractionDigits: asset.currency === "IDR" ? 0 : 2,
    maximumFractionDigits: 4,
  }).format(value);
}
