import { useEffect, useState } from "react";
import { marketData, type TrackRecord } from "./api";

// The replay only changes when the price history does, so one answer serves
// every visit to the track record for half an hour.
const TTL_MS = 30 * 60_000;
let cached: { at: number; promise: Promise<TrackRecord> } | null = null;

function load(): Promise<TrackRecord> {
  if (cached && Date.now() - cached.at < TTL_MS) return cached.promise;
  const promise = marketData.evidence();
  const entry = { at: Date.now(), promise };
  cached = entry;
  // A failed request must not be served from cache: the next mount retries.
  promise.catch(() => {
    if (cached === entry) cached = null;
  });
  return promise;
}

export interface EvidenceState {
  data: TrackRecord | null;
  loading: boolean;
  error: string | null;
}

export function useEvidence(): EvidenceState {
  const [state, setState] = useState<{ data: TrackRecord | null; error: string | null }>({
    data: null,
    error: null,
  });

  useEffect(() => {
    let cancelled = false;
    load().then(
      (data) => {
        if (!cancelled) setState({ data, error: null });
      },
      (err) => {
        if (!cancelled) setState({ data: null, error: String(err) });
      }
    );
    return () => {
      cancelled = true;
    };
  }, []);

  return {
    data: state.data,
    loading: state.data === null && state.error === null,
    error: state.error,
  };
}
