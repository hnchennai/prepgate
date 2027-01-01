"use client";

import { useEffect, useRef, useState } from "react";
import { PendingButton } from "@/components/pending-button";
import { Button } from "@/components/ui/button";

/**
 * A confirm dialog (DESIGN.md sections 4 and 6): for a destructive action, or for the screen's one
 * primary action when it needs a summary first (Apply, D62). The opener calls nothing but
 * `beforeOpen`, when given: it stays enabled, waits for that answer, and opens the dialog only on
 * true (3b-2 fix round 1, item 8: a press is never lost to a disabled button). The confirm button is the shared PendingButton, so one press makes one call (AC 26).
 * "Keep" closes the dialog through the dialog form, with no call at all. Once the work has started
 * nothing here can take it back, so until it ends Keep is off and Escape does not close the dialog
 * (5b fix round 1, item 4).
 */
export function ConfirmDialog({
  opener,
  title,
  body,
  keepLabel,
  confirmLabel,
  confirmPendingLabel,
  onStart,
  confirm,
  tone = "destructive",
  openerDisabled = false,
  openerDescribedBy,
  beforeOpen,
}: {
  opener: string;
  title: string;
  body: React.ReactNode;
  keepLabel: string;
  confirmLabel: string;
  confirmPendingLabel: string;
  /** Called in the press of the confirm button itself, as `PendingButton` does. */
  onStart?: () => void;
  confirm: () => Promise<void>;
  tone?: "destructive" | "primary";
  openerDisabled?: boolean;
  /** The id of the sentence that says why the opener is disabled. */
  openerDescribedBy?: string;
  /** Asked on each press of the opener. The dialog opens when it answers true. */
  beforeOpen?: () => Promise<boolean>;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const opening = useRef(false);
  const [waiting, setWaiting] = useState(false);
  const [sending, setSending] = useState(false);
  // Chrome closes on a second Escape whatever the cancel event is told, so the key itself is
  // refused, wherever the focus is: the pressed button is disabled and has lost it.
  useEffect(() => {
    if (!sending) return;
    const refuse = (event: KeyboardEvent) => {
      if (event.key === "Escape") event.preventDefault();
    };
    window.addEventListener("keydown", refuse, true);
    return () => window.removeEventListener("keydown", refuse, true);
  }, [sending]);
  async function open() {
    if (!beforeOpen) return ref.current?.showModal();
    if (opening.current) return;
    opening.current = true;
    setWaiting(true);
    try {
      if (await beforeOpen()) ref.current?.showModal();
    } finally {
      opening.current = false;
      setWaiting(false);
    }
  }
  return (
    <>
      <Button variant={tone} aria-haspopup="dialog" aria-busy={waiting || undefined} disabled={openerDisabled} aria-describedby={openerDescribedBy} onClick={() => void open()}>
        {opener}
      </Button>
      <dialog
        ref={ref}
        onCancel={(event) => {
          if (sending) event.preventDefault();
        }}
        aria-labelledby="confirm-title"
        aria-describedby="confirm-body"
        className="m-auto w-[min(480px,calc(100vw-32px))] rounded-lg border border-rule bg-surface p-6 text-ink shadow-[0_8px_24px_rgba(20,33,61,0.16)] backdrop:bg-ink/30"
      >
        <h2 id="confirm-title" className="text-section">
          {title}
        </h2>
        <div id="confirm-body" className="mt-3 grid gap-3">
          {typeof body === "string" ? <p>{body}</p> : body}
        </div>
        <div className="mt-6 flex flex-wrap justify-end gap-3">
          <form method="dialog">
            <Button autoFocus disabled={sending}>
              {keepLabel}
            </Button>
          </form>
          <PendingButton
            variant={tone}
            label={confirmLabel}
            pendingLabel={confirmPendingLabel}
            onStart={() => {
              setSending(true);
              onStart?.();
            }}
            action={async () => {
              try {
                await confirm();
              } finally {
                // Closed however the press ends, so the page beneath shows what happened.
                ref.current?.close();
                setSending(false);
              }
            }}
          />
        </div>
      </dialog>
    </>
  );
}
