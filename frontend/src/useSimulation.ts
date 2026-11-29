import { useEffect, useState } from "react";
import { marketData, type Simulation } from "./api";

// Prices move while the user flips between 7/30/90 days, so share the answer
// across cards and drop it after the same window useSeries uses.
const TTL_MS = 5 * 60_000;
const cache = new Map<string, { at: number; promise: Promise<Simulation> }>();

function load(source: string, horizon: number): Promise<Simulation> {
  const key = `${source}:${horizon}`;
  const hit = cache.get(key);
  if (hit && Date.now() - hit.at < TTL_MS) return hit.promise;
  // 180 days covers a 90-day horizon with ~90 windows while keeping the
  // minute-logged crypto series from making this an expensive query.
  const promise = marketData.simulate(source, horizon, 180);
  promise.catch(() => cache.delete(key));
  cache.set(key, { at: Date.now(), promise });
  return promise;
}

export interface SimulationState {
  data: Simulation | null;
  loading: boolean;
  error: string | null;
}

export function useSimulation(source: string, horizon: number): SimulationState {
  const key = `${source}:${horizon}`;
  const [state, setState] = useState<{ key: string; data: Simulation | null; error: string | null }>({
    key: "",
    data: null,
    error: null,
  });

  useEffect(() => {
    let cancelled = false;
    load(source, horizon).then(
      (data) => {
        if (!cancelled) setState({ key, data, error: null });
      },
      (err) => {
        if (!cancelled) setState({ key, data: null, error: String(err) });
      }
    );
    return () => {
      cancelled = true;
    };
  }, [key, source, horizon]);

  const fresh = state.key === key;
  return {
    data: fresh ? state.data : null,
    loading: !fresh,
    error: fresh ? state.error : null,
  };
}
