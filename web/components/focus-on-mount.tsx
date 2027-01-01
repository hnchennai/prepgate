"use client";

import { useEffect, useRef } from "react";

/**
 * Moves the focus to what it holds when that first shows. For the line that says how a press on
 * another page ended: the button that was pressed is gone, and the reader starts at the answer.
 */
export function FocusOnMount({ children, ...props }: React.ComponentProps<"div">) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => ref.current?.focus(), []);
  return (
    <div ref={ref} tabIndex={-1} {...props}>
      {children}
    </div>
  );
}
