import { tip } from "../tips";

export function UnpricedToggle({ count, open, onToggle }: { count: number; open: boolean; onToggle: () => void }) {
  return (
    <button type="button" className="btn btn-ghost unpriced-toggle" aria-expanded={open} onClick={onToggle} {...tip("assets.unpriced")}>
      {`${open ? "Hide" : "Show"} ${count} ${count === 1 ? "asset" : "assets"} without a current price`}
      <i className={`ph ${open ? "ph-caret-up" : "ph-caret-down"}`} aria-hidden="true" />
    </button>
  );
}
