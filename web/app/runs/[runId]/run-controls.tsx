"use client";

import { CircleX } from "lucide-react";
import Link from "next/link";
import { unstable_rethrow } from "next/navigation";
import { useEffect, useId, useRef, useState } from "react";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { PendingButton } from "@/components/pending-button";
import { shortRunId } from "@/lib/run-id";
import type { Sheet } from "@/lib/run-records";
import { cancelJob, deleteRun, startInspect, type RunActionProblem } from "./actions";

/** What a press can show: fixed words, and where the next step is on another page. */
type Shown = Omit<RunActionProblem, "next"> & { next: React.ReactNode };

// No answer came back: the press may have been lost, or its answer. Neither is claimed.
const NO_ANSWER: Shown = { what: "No answer came back, so whether this press changed anything is not known.", next: "Reload the page to see where the run is." };
const DELETE_NO_ANSWER: Shown = {
  what: "No answer came back, so whether the run was deleted is not known.",
  next: (
    <>
      <Link href="/" className="underline underline-offset-2">
        Open the list of runs
      </Link> to see whether this run is still there.
    </>
  ),
};

/** Runs a run-page action. A redirect is how a press ends well: it is let through to Next.js. */
function useRunAction(noAnswer: Shown = NO_ANSWER) {
  const [problem, setProblem] = useState<Shown | null>(null);
  async function run(action: () => Promise<RunActionProblem>) {
    try {
      setProblem(await action());
    } catch (error) {
      unstable_rethrow(error);
      setProblem(noAnswer);
    }
  }
  // In the press itself, not in the work: React shows what the work sets only once it ends, so the same
  // answer twice would change nothing on the page, and a screen reader would say it once.
  const clear = () => setProblem(null);
  return { problem, run, clear };
}

function Problem({ problem }: { problem: Shown | null }) {
  return problem ? (
    <div role="alert" className="grid gap-1 rounded-lg border border-fail bg-surface p-4" data-testid="action-problem">
      <p className="flex items-start gap-2 font-medium text-fail">
        <CircleX aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
        {problem.what}
      </p>
      <p className="text-ink-muted">{problem.next}</p>
    </div>
  ) : null;
}

/** "Start Inspect" for a stored file whose Inspect has not started. */
export function StartInspect({ runId }: { runId: string }) {
  const { problem, run, clear } = useRunAction();
  return (
    <div className="grid justify-items-start gap-3">
      <PendingButton variant="primary" label="Start Inspect" pendingLabel="Starting Inspect…" onStart={clear} action={() => run(() => startInspect(runId, null))} />
      <Problem problem={problem} />
    </div>
  );
}

/** Which sheet to read, for a workbook with more than one (D45, AC 2). */
/**
 * The sheet choice. `chosen` is a sheet already written for this run (S1) whose Inspect did not
 * start: it is preselected and the only one offered, as the run can read no other.
 */
export function PickSheet({ runId, sheets, chosen = null }: { runId: string; sheets: Sheet[]; chosen?: number | null }) {
  const { problem, run, clear } = useRunAction();
  const [picked, setPicked] = useState<number | null>(chosen);
  const [unpicked, setUnpicked] = useState(false);
  // Bumped on each press with no sheet picked, so focus moves to the choice once the alert shows (N6).
  const [focusRequest, setFocusRequest] = useState(0);
  const choice = useRef<HTMLFieldSetElement>(null);
  const name = useId();
  useEffect(() => {
    if (focusRequest > 0) choice.current?.querySelector<HTMLInputElement>("input[type='radio']")?.focus();
  }, [focusRequest]);
  return (
    <div className="grid justify-items-start gap-4">
      <fieldset ref={choice} className="grid gap-2" aria-describedby={unpicked ? `${name}-error` : undefined}>
        <legend className="mb-2 font-medium">Which sheet holds the loan tape?</legend>
        {sheets.map((sheet) => (
          <label key={sheet.index} className="flex items-center gap-2">
            <input
              type="radio"
              name={name}
              value={sheet.index}
              checked={picked === sheet.index}
              disabled={chosen !== null && sheet.index !== chosen}
              onChange={() => {
                setPicked(sheet.index);
                setUnpicked(false);
              }}
              className="size-4 accent-accent focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
            />
            <span className="tabular-nums text-ink-muted">Sheet {sheet.index}</span>
            {/* D54: a sheet name from the file is data: shown in mono, as the file has it. */}
            {sheet.name ? <span className="font-mono text-mono">{sheet.name}</span> : null}
            {sheet.hidden ? <span className="text-caption text-ink-muted">(hidden in Excel)</span> : null}
          </label>
        ))}
      </fieldset>
      {chosen !== null ? (
        <p className="text-caption text-ink-muted">
          Sheet {chosen} is the sheet chosen for this run. To read another sheet, start a new run with the file.
        </p>
      ) : null}
      {unpicked ? (
        <p id={`${name}-error`} role="alert" className="flex items-center gap-1.5 text-caption text-fail">
          <CircleX aria-hidden="true" className="size-4 shrink-0" />
          Pick a sheet first.
        </p>
      ) : null}
      <PendingButton
        variant="primary"
        label="Inspect this sheet"
        pendingLabel="Starting Inspect…"
        onStart={clear}
        action={async () => {
          if (picked === null) {
            setUnpicked(true);
            setFocusRequest((n) => n + 1);
            return;
          }
          await run(() => startInspect(runId, picked));
        }}
      />
      <Problem problem={problem} />
    </div>
  );
}

/** Cancel a running job, after a confirm (D46). */
export function CancelJob({ runId, job }: { runId: string; job: "inspect" | "apply" }) {
  const { problem, run, clear } = useRunAction();
  const word = job === "inspect" ? "Inspect" : "Apply";
  return (
    <div className="grid justify-items-start gap-3">
      <ConfirmDialog
        opener={`Cancel ${word}`}
        title={`Cancel ${word}?`}
        body={`${word} will stop before it finishes. Cancelling deletes the uploaded file. To check this file afterwards, start a new run with it.`}
        keepLabel="Keep running"
        confirmLabel={`Cancel ${word}`}
        confirmPendingLabel="Cancelling…"
        onStart={clear}
        confirm={() => run(() => cancelJob(runId))}
      />
      <Problem problem={problem} />
    </div>
  );
}

/** Delete the whole run, after a confirm (D71). Not offered while a job runs. */
export function DeleteRun({ runId }: { runId: string }) {
  const { problem, run, clear } = useRunAction(DELETE_NO_ANSWER);
  return (
    <div className="grid justify-items-start gap-3" data-testid="delete-run">
      <ConfirmDialog
        opener="Delete this run"
        title={`Delete run ${shortRunId(runId)}?`}
        body={
          <>
            <p>This cannot be undone. It deletes the run&apos;s details, results, review, masked file and evidence pack, and the uploaded file if it is still here.</p>
            <p>Copies you have downloaded stay where you saved them.</p>
            <p>PrepGate keeps a short record: the run id, the times, and the uploaded file&apos;s fingerprint (SHA-256) and size.</p>
          </>
        }
        keepLabel="Keep the run"
        confirmLabel="Delete this run"
        confirmPendingLabel="Deleting…"
        onStart={clear}
        confirm={() => run(() => deleteRun(runId))}
      />
      <Problem problem={problem} />
    </div>
  );
}
