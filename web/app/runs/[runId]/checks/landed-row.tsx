"use client";

import { usePathname } from "next/navigation";
import { useEffect } from "react";
import { landOn } from "@/lib/land-row";

/**
 * Marks and focuses the row a link landed on, on a hard load and on a client navigation (fix
 * round 1 item 8). Renders nothing.
 */
export function LandedRow() {
  const pathname = usePathname();
  useEffect(() => {
    const land = () => landOn(document, window.location.hash);
    land();
    // A client navigation may set the address a frame later.
    const frame = requestAnimationFrame(land);
    window.addEventListener("hashchange", land);
    window.addEventListener("popstate", land);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener("hashchange", land);
      window.removeEventListener("popstate", land);
    };
  }, [pathname]);
  return null;
}
