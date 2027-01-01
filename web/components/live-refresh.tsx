"use client";

import { useRouter } from "next/navigation";
import { useEffect } from "react";

/**
 * Reads the page again from the server every 1.5 seconds while a job runs (scenarios 7 to 10).
 * The run page keeps it mounted and says whether a job runs: when the job ends, the timer stops.
 * Nothing moves or spins: the new state replaces the old in place.
 */
export function LiveRefresh({ active, everyMs = 1500 }: { active: boolean; everyMs?: number }) {
  const router = useRouter();
  useEffect(() => {
    if (!active) return;
    const timer = window.setInterval(() => router.refresh(), everyMs);
    return () => window.clearInterval(timer);
  }, [router, everyMs, active]);
  return null;
}
