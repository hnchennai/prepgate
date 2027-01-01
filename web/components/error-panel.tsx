"use client";

import { CircleX } from "lucide-react";
import { PendingButton } from "@/components/pending-button";

// What failed, what was not changed, what to do next (DESIGN.md section 7). Shared by app/error.tsx
// and app/global-error.tsx. It takes no error: the message and digest can carry paths or data.
export function ErrorPanel({ retry }: { retry: () => void }) {
  return (
    <section role="alert" className="grid justify-items-start gap-3 rounded-lg border border-fail bg-surface p-4" data-testid="error-page">
      <h1 className="flex items-center gap-2 text-section text-fail">
        <CircleX aria-hidden="true" className="size-5" />
        This page could not be shown.
      </h1>
      <p>Nothing was changed.</p>
      <p className="text-ink-muted">Try again. If it fails again, restart the web app.</p>
      <PendingButton action={async () => retry()} label="Try again" pendingLabel="Trying again…" />
    </section>
  );
}
