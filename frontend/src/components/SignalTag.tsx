import { SIG, type Signal } from "../signal";
import { tip, type TipId } from "../tips";

const SIZES = {
  xs: { padding: "1px 7px", fontSize: 10 },
  sm: {},
  lg: { fontSize: 18, fontWeight: 500, letterSpacing: ".04em", padding: "6px 18px", borderRadius: "var(--radius-md)" },
  md: { fontSize: 15, fontWeight: 500, padding: "5px 12px", borderRadius: "var(--radius-md)" },
} as const;

/** Inside a row or button a tag cannot take focus, so `inert` keeps only the tip. */
function tagHooks(id: TipId | null, inert: boolean) {
  if (!id) return {};
  const hooks = { ...tip(id), "data-tip-side": "left" };
  return inert ? hooks : { ...hooks, tabIndex: 0, "data-tip-term": "" };
}

/** Displays the API's signal as-is. `undefined` = no stats (yet). */
export function SignalTag({
  signal,
  loading,
  size = "sm",
  inert = false,
}: {
  signal: Signal | undefined;
  loading?: boolean;
  size?: keyof typeof SIZES;
  inert?: boolean;
}) {
  const term = inert || loading ? "" : " term";
  if (!signal) {
    return (
      <span
        className={`tag tag-neutral${term}`}
        style={{ ...SIZES[size], justifyContent: "center", opacity: loading ? 0.6 : 1 }}
        {...tagHooks(loading ? null : "signal.none", inert)}
      >
        {loading ? "…" : "No data"}
      </span>
    );
  }
  const c = SIG[signal];
  return (
    <span
      className={`tag${term}`}
      style={{ ...SIZES[size], justifyContent: "center", background: c.bg, color: c.fg }}
      {...tagHooks(`signal.${signal}`, inert)}
    >
      {signal}
    </span>
  );
}
