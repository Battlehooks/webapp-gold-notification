import { useSyncExternalStore } from "react";
import { agentEnabled } from "./api";

// Hash-based so the static nginx container needs no rewrite rules and the
// browser back button works.
export type Route =
  | { page: "home" }
  | { page: "assets" }
  | { page: "ask" }
  | { page: "asset"; source: string }
  | { page: "watchlist"; assetId?: string }
  | { page: "track-record"; source?: string }
  | { page: "agent" };

function parse(hash: string): Route {
  const parts = hash.replace(/^#\/?/, "").split("/").filter(Boolean);
  switch (parts[0]) {
    case "assets":
      return { page: "assets" };
    case "ask":
      return { page: "ask" };
    case "agent":
      return agentEnabled ? { page: "agent" } : { page: "home" };
    case "watchlist":
      return { page: "watchlist", assetId: parts[1] };
    case "track-record":
      return { page: "track-record", source: parts[1] ? decodeURIComponent(parts[1]) : undefined };
    case "asset":
      if (parts[1]) return { page: "asset", source: decodeURIComponent(parts[1]) };
      return { page: "home" };
    default:
      return { page: "home" };
  }
}

function subscribe(listener: () => void) {
  window.addEventListener("hashchange", listener);
  return () => window.removeEventListener("hashchange", listener);
}

export function useRoute(): Route {
  const hash = useSyncExternalStore(subscribe, () => window.location.hash);
  return parse(hash);
}

export function go(path: string): void {
  window.location.hash = path.startsWith("/") ? path : `/${path}`;
  window.scrollTo(0, 0);
}

export const assetPath = (source: string) => `/asset/${encodeURIComponent(source)}`;
