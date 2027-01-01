"use client";

import { useEffect, useState } from "react";

export const STILL_WORKING = "Still working. Large files take a few minutes.";
const AFTER_MS = 8_000;

/**
 * DESIGN.md section 7: after 8 seconds of a running job, one plain line. Its space is kept from
 * the start, so the page does not move when it appears.
 */
export function StillWorking({ startedAt }: { startedAt: string }) {
  const [shown, setShown] = useState(false);
  useEffect(() => {
    const started = Date.parse(startedAt);
    const wait = Number.isNaN(started) ? AFTER_MS : Math.max(0, started + AFTER_MS - Date.now());
    const timer = window.setTimeout(() => setShown(true), wait);
    return () => window.clearTimeout(timer);
  }, [startedAt]);
  return (
    <p aria-live="polite" className={shown ? "text-ink-muted" : "invisible"} data-testid="still-working">
      {shown ? STILL_WORKING : " "}
    </p>
  );
}
