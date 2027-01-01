"use client";

import { CircleCheck, CircleX, TriangleAlert } from "lucide-react";
import { useState } from "react";
import { PendingButton } from "@/components/pending-button";
import { START_COMMAND, type EngineStatus } from "@/lib/engine-status";

export function EngineStatusView({ initial, check }: { initial: EngineStatus; check: () => Promise<EngineStatus> }) {
  const [status, setStatus] = useState(initial);
  const [failed, setFailed] = useState(false);

  async function checkAgain() {
    try {
      setStatus(await check());
      setFailed(false);
    } catch {
      // The action did not reach the web server. Its message is never shown.
      setFailed(true);
    }
  }

  return (
    <div className="flex min-h-9 flex-wrap items-center gap-x-4 gap-y-2 text-caption text-ink-muted" data-testid="engine-status">
      {status.running ? (
        <p className="flex items-center gap-1.5">
          <CircleCheck aria-hidden="true" className="size-4 text-pass" />
          <span>Engine running, version {status.version}</span>
        </p>
      ) : (
        <p className="flex flex-wrap items-center gap-x-1.5 gap-y-1">
          <TriangleAlert aria-hidden="true" className="size-4 text-warn" />
          <span className="font-medium text-ink">Engine not running.</span>
          <span>Start PrepGate again from its folder with</span>
          <code className="font-mono text-mono text-ink">{START_COMMAND}</code>
        </p>
      )}
      <PendingButton action={checkAgain} label="Check again" pendingLabel="Checking…" size="small" />
      {failed ? (
        <p role="alert" className="flex items-center gap-1.5 text-fail">
          <CircleX aria-hidden="true" className="size-4" />
          <span>Could not reach the web app. Nothing changed. Reload the page.</span>
        </p>
      ) : null}
    </div>
  );
}
