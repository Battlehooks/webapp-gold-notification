import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { TIPS, tip, type TipId } from "../tips";

const SHOW_DELAY_MS = 80;
const GRACE_MS = 120;
const WARM_MS = 300;
const GAP = 6;
const EDGE = 8;
// A tap on a term inside these keeps its own action, so no explanation opens.
const NOT_TAPPABLE = "a,button,label,input,select,summary,tr[data-row-link]";

type Cause = "hover" | "focus" | "tap";
type Side = "top" | "bottom" | "left" | "right";
interface Shown {
  anchor: HTMLElement;
  id: TipId;
  describe: Element;
  cause: Cause;
  open: boolean;
  instant: boolean;
}

export function Term({ id, children }: { id: TipId; children: ReactNode }) {
  return (
    <span className="term" tabIndex={0} data-tip-term="" {...tip(id)}>
      {children}
    </span>
  );
}

const triggerOf = (target: EventTarget | null) =>
  target instanceof Element ? target.closest<HTMLElement>("[data-tip]") : null;
const isTerm = (el: HTMLElement) => el.hasAttribute("data-tip-term");
const isTappableTerm = (el: HTMLElement) => isTerm(el) && !el.closest(NOT_TAPPABLE);

/** One explanation bubble for every `data-tip` element on the page. */
export function TooltipLayer() {
  const [shown, setShown] = useState<Shown | null>(null);
  const tipId = useId();
  const tipRef = useRef<HTMLDivElement>(null);
  const shownRef = useRef<Shown | null>(null);
  const suppressed = useRef<HTMLElement | null>(null);
  const modality = useRef<"pointer" | "keyboard">("pointer");
  const pointerKind = useRef("");
  const closedAt = useRef(0);
  const showTimer = useRef(0);
  const hideTimer = useRef(0);

  useEffect(() => {
    // Closes the bubble if its trigger leaves the page (e.g. a re-render removed it).
    const observer = new MutationObserver(() => {
      const current = shownRef.current;
      if (current && !current.anchor.isConnected) close();
    });

    function commit(next: Shown | null) {
      shownRef.current = next;
      setShown(next);
      if (next) observer.observe(document.body, { childList: true, subtree: true });
      else observer.disconnect();
    }

    function clearTimers() {
      window.clearTimeout(showTimer.current);
      window.clearTimeout(hideTimer.current);
    }

    function close() {
      clearTimers();
      const current = shownRef.current;
      if (!current) return;
      if (current.open) closedAt.current = Date.now();
      commit(null);
    }

    function show(anchor: HTMLElement, describe: Element, cause: Cause) {
      clearTimers();
      const current = shownRef.current;
      const instant = !!current?.open || cause === "tap" ||
        (cause === "hover" && Date.now() - closedAt.current < WARM_MS);
      const next: Shown = { anchor, id: anchor.dataset.tip as TipId, describe, cause, open: instant, instant };
      commit(next);
      if (!instant) {
        showTimer.current = window.setTimeout(() => {
          if (shownRef.current === next) commit({ ...next, open: true });
        }, SHOW_DELAY_MS);
      }
    }

    // The pointer is no longer on a trigger: cancel a pending hover, or let an open one fade.
    function hoverOut() {
      const current = shownRef.current;
      if (current?.cause !== "hover") return;
      if (current.open) {
        window.clearTimeout(hideTimer.current);
        hideTimer.current = window.setTimeout(close, GRACE_MS);
      } else {
        close();
      }
    }

    function onPointerOver(event: PointerEvent) {
      if (event.pointerType === "touch") return;
      const target = event.target;
      if (target instanceof Node && tipRef.current?.contains(target)) {
        window.clearTimeout(hideTimer.current);
        return;
      }
      const trigger = triggerOf(target);
      if (!trigger) {
        suppressed.current = null;
        hoverOut();
      } else if (trigger === shownRef.current?.anchor) {
        window.clearTimeout(hideTimer.current);
      } else if (trigger === suppressed.current) {
        hoverOut();
      } else {
        suppressed.current = null;
        show(trigger, trigger, "hover");
      }
    }

    function onPointerOut(event: PointerEvent) {
      if (event.pointerType === "touch") return;
      if (event.relatedTarget === null && shownRef.current?.cause === "hover") {
        window.clearTimeout(hideTimer.current);
        hideTimer.current = window.setTimeout(close, GRACE_MS);
      }
    }

    function onFocusIn(event: FocusEvent) {
      if (modality.current !== "keyboard") return;
      const trigger = triggerOf(event.target);
      if (trigger) show(trigger, event.target as Element, "focus");
    }

    function onFocusOut(event: FocusEvent) {
      const current = shownRef.current;
      if (current && event.target instanceof Node && current.anchor.contains(event.target)) close();
    }

    function onPointerDown(event: PointerEvent) {
      modality.current = "pointer";
      pointerKind.current = event.pointerType;
      const target = event.target;
      if (target instanceof Node && tipRef.current?.contains(target)) return;
      const trigger = triggerOf(target);
      if (trigger && isTappableTerm(trigger)) return; // the click decides
      close();
      if (event.pointerType !== "touch") suppressed.current = trigger;
    }

    function onClick(event: MouseEvent) {
      const trigger = triggerOf(event.target);
      if (!trigger) return;
      if (isTappableTerm(trigger) && (pointerKind.current === "touch" || pointerKind.current === "pen")) {
        if (shownRef.current?.anchor === trigger) close();
        else show(trigger, trigger, "tap");
        return;
      }
      if (!isTerm(trigger)) {
        close();
        suppressed.current = trigger;
      }
    }

    function onKeyDown(event: KeyboardEvent) {
      modality.current = "keyboard";
      const current = shownRef.current;
      if (!current || event.key !== "Escape") return;
      if (current.open) {
        // Stops the first Escape at the bubble; a dialog underneath stays open.
        event.preventDefault();
        event.stopImmediatePropagation();
        close();
        suppressed.current = current.anchor;
      } else {
        close();
      }
    }

    function onScroll() {
      const current = shownRef.current;
      // A pending focus bubble survives: tabbing scrolls new elements into view.
      if (current && (current.open || current.cause === "hover")) close();
    }

    function listen<K extends keyof WindowEventMap>(type: K, handler: (event: WindowEventMap[K]) => void) {
      window.addEventListener(type, handler, true);
      return () => window.removeEventListener(type, handler, true);
    }

    const stops = [
      listen("pointerover", onPointerOver),
      listen("pointerout", onPointerOut),
      listen("pointerdown", onPointerDown),
      listen("click", onClick),
      listen("focusin", onFocusIn),
      listen("focusout", onFocusOut),
      listen("keydown", onKeyDown),
      listen("scroll", onScroll),
      listen("resize", close),
      listen("hashchange", close),
      // Focus leaving an element also fires here; only window blur should close.
      listen("blur", (event) => {
        if (event.target === window) close();
      }),
    ];

    return () => {
      stops.forEach((stop) => stop());
      observer.disconnect();
      window.clearTimeout(showTimer.current);
      window.clearTimeout(hideTimer.current);
    };
  }, []);

  useLayoutEffect(() => {
    const node = tipRef.current;
    if (!shown || !node) return;
    const r = shown.anchor.getBoundingClientRect();
    const w = node.offsetWidth;
    const h = node.offsetHeight;
    const vw = document.documentElement.clientWidth;
    const vh = document.documentElement.clientHeight;
    const clampX = (x: number) => Math.max(EDGE, Math.min(x, vw - w - EDGE));
    const clampY = (y: number) => Math.max(EDGE, Math.min(y, vh - h - EDGE));
    const centreX = r.left + r.width / 2 - w / 2;
    const centreY = r.top + r.height / 2 - h / 2;
    const above = r.top - GAP - h;
    const below = r.bottom + GAP;

    let side: Side;
    let x: number;
    let y: number;
    if (shown.anchor.hasAttribute("data-tip-side") && r.left - GAP - w >= EDGE) {
      side = "left";
      x = r.left - GAP - w;
      y = centreY;
    } else if (shown.anchor.hasAttribute("data-tip-side") && r.right + GAP + w <= vw - EDGE) {
      side = "right";
      x = r.right + GAP;
      y = centreY;
    } else if (above >= EDGE) {
      side = "top";
      x = centreX;
      y = above;
    } else if (below + h <= vh - EDGE) {
      side = "bottom";
      x = centreX;
      y = below;
    } else if (r.top >= vh - r.bottom) {
      side = "top";
      x = centreX;
      y = above;
    } else {
      side = "bottom";
      x = centreX;
      y = below;
    }
    node.style.left = `${clampX(x)}px`;
    node.style.top = `${clampY(y)}px`;
    node.dataset.side = side;
  }, [shown]);

  // The trigger names the bubble for assistive tech while it is shown.
  const describe = shown?.describe ?? null;
  useLayoutEffect(() => {
    if (!describe) return;
    const previous = describe.getAttribute("aria-describedby");
    describe.setAttribute("aria-describedby", previous ? `${previous} ${tipId}` : tipId);
    return () => {
      if (previous === null) describe.removeAttribute("aria-describedby");
      else describe.setAttribute("aria-describedby", previous);
    };
  }, [describe, tipId]);

  if (!shown) return null;
  return createPortal(
    <div
      ref={tipRef}
      id={tipId}
      role="tooltip"
      className="tip"
      data-open={shown.open || undefined}
      data-instant={shown.instant || undefined}
      data-touch={shown.cause === "tap" || undefined}
    >
      {TIPS[shown.id]}
    </div>,
    shown.anchor.closest("dialog") ?? document.body,
  );
}
