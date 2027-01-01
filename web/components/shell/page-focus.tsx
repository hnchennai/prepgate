"use client";

import { usePathname } from "next/navigation";
import { useEffect, useRef } from "react";

const SETTLE_MS = 50;

/**
 * Keeps the keyboard's place when the control that had it goes away (D77): with its page, or on the
 * same page, as "Cancel Inspect" does when the job has stopped. The browser then leaves the focus on
 * nothing: a screen reader says nothing, and the next Tab starts at the top. The focus goes to the
 * page's title, once it is there. It is never taken from a control: one that is still on screen, one
 * the person moved to since, or a field being typed in. A person who left a control by hand, with a
 * press beside it, is left alone too. A first load keeps the browser's own start, and a link to one
 * check is left to `LandedRow`.
 */
export function PageFocus() {
  const pathname = usePathname();
  const shown = useRef(pathname);
  /** The control that has the focus, or had it when it went away. */
  const last = useRef<Element | null>(null);
  const waiting = useRef(false);

  useEffect(() => {
    const onNothing = () => document.activeElement === null || document.activeElement === document.body;
    const land = () => {
      if (!waiting.current) return;
      const title = onNothing() ? document.querySelector<HTMLElement>("main h1") : null;
      if (onNothing() && title === null) return;
      waiting.current = false;
      title?.setAttribute("tabindex", "-1");
      title?.focus({ preventScroll: true });
    };
    if (shown.current !== pathname) {
      shown.current = pathname;
      last.current = null;
      waiting.current = window.location.hash === "";
      land();
    }
    const focused = (event: FocusEvent) => void (last.current = event.target as Element);
    // A control left by hand is still there a moment later, and can still be used. One that was turned
    // off by its own press, or taken off the page, was not left by hand.
    const left = (event: FocusEvent) => {
      const control = event.target as Element;
      window.setTimeout(() => {
        if (last.current === control && control.isConnected && !control.matches(":disabled") && onNothing()) last.current = null;
      });
    };
    const watch = new MutationObserver(() => {
      // The address changes before the page does: the effect above answers for a page change.
      if (window.location.pathname === shown.current && last.current !== null && !last.current.isConnected) {
        last.current = null;
        // A page may have a better place of its own for the focus. It goes first.
        window.setTimeout(() => {
          waiting.current = true;
          land();
        }, SETTLE_MS);
      }
      land();
    });
    document.addEventListener("focusin", focused);
    document.addEventListener("focusout", left);
    watch.observe(document.body, { childList: true, subtree: true });
    return () => {
      document.removeEventListener("focusin", focused);
      document.removeEventListener("focusout", left);
      watch.disconnect();
    };
  }, [pathname]);
  return null;
}
