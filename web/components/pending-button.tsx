"use client";

import { useEffect, useRef, useTransition } from "react";
import { Button, type ButtonProps } from "@/components/ui/button";
import { cn } from "@/lib/utils";

export interface PendingButtonProps extends Omit<ButtonProps, "onClick" | "children" | "asChild" | "type" | "ref"> {
  /** The work. The button stays pending until it resolves and the new state is on screen. */
  action: () => Promise<void>;
  /** Called in the press itself, before the work: a state set here shows while the work runs. */
  onStart?: () => void;
  /** The verb at rest: "Check again". */
  label: string;
  /** The verb while working, in the -ing form: "Checking…". */
  pendingLabel: string;
}

/**
 * The shared pending button (constitution 4, DESIGN.md section 7). Every action uses it.
 * Disabled at once, shows its own -ing verb, keeps its width, sets aria-busy, and makes one call
 * however often it is pressed. A browser takes the focus from a button that is turned off and leaves
 * it on nothing, so the keyboard would lose its place: when the work ends, the button takes the focus
 * back, unless the focus is somewhere by then (D77).
 */
export function PendingButton({ action, onStart, label, pendingLabel, disabled, className, ...props }: PendingButtonProps) {
  const [isPending, startTransition] = useTransition();
  // Set in the click itself: a second click in the same tick, before React re-renders, is refused.
  const inFlight = useRef(false);
  const button = useRef<HTMLButtonElement>(null);
  const hadFocus = useRef(false);

  useEffect(() => {
    if (isPending || !hadFocus.current) return;
    hadFocus.current = false;
    if (document.activeElement === null || document.activeElement === document.body) button.current?.focus({ preventScroll: true });
  }, [isPending]);

  function handleClick() {
    if (inFlight.current) return;
    inFlight.current = true;
    hadFocus.current = document.activeElement === button.current;
    onStart?.();
    startTransition(async () => {
      try {
        await action();
      } finally {
        inFlight.current = false;
      }
    });
  }

  const pending = isPending;
  return (
    <Button
      {...props}
      ref={button}
      type="button"
      className={cn(className)}
      disabled={disabled || pending}
      aria-busy={pending}
      onClick={handleClick}
    >
      {/* Both labels share one grid cell, so the button is as wide as the longer one, always. */}
      <span data-slot="label-sizer" className="grid">
        <span data-slot="label-visible" className="[grid-area:1/1]">
          {pending ? pendingLabel : label}
        </span>
        <span data-slot="label-hidden" aria-hidden="true" className="invisible [grid-area:1/1]">
          {pending ? label : pendingLabel}
        </span>
      </span>
    </Button>
  );
}
