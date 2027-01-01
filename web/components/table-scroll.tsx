import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

/**
 * The box a data table scrolls in (DESIGN.md section 4): sideways inside the table, never the
 * page, and up and down inside a bounded height, so the sticky header has something to stick
 * to. A wrapper that scrolls sideways only never scrolls up and down, and a header inside it
 * does not stick (0b review). Focusable, so the keyboard can scroll it.
 */
export function TableScroll({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div role="region" aria-label={label} tabIndex={0} className="max-h-[min(72vh,800px)] overflow-auto rounded-lg border border-rule bg-surface">
      {children}
    </div>
  );
}

/** A sticky column header cell. The bottom rule is drawn inside it, as a border would scroll away. */
export function StickyTh({ children, numeric = false, className }: { children: ReactNode; numeric?: boolean; className?: string }) {
  return (
    <th
      scope="col"
      className={cn(
        "sticky top-0 z-10 h-10 bg-surface px-4 text-caption font-medium whitespace-nowrap text-ink-muted shadow-[inset_0_-1px_0_var(--color-rule)]",
        numeric ? "text-right" : "text-left",
        className,
      )}
    >
      {children}
    </th>
  );
}
