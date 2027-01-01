"use server";

import { headers } from "next/headers";
import { redirect, RedirectType } from "next/navigation";
import { describeCode, type CodeWords } from "@/lib/error-codes";
import { isRunId } from "@/lib/run-id";
import { NO_ANSWER } from "@/lib/run-view";
import { isFromOwnPage } from "@/lib/server/host";
import { resolveHome } from "@/lib/server/run-store";
import { deleteRun as askToDelete } from "@/lib/server/run-delete";
import { cancelRun, continueRun } from "@/lib/server/upload";

/** Why a press on the run page did nothing. Fixed words, mapped from a code on this side. */
export type RunActionProblem = CodeWords;

const ENGINE_DOWN: CodeWords = { what: "The engine is not running. Nothing was changed.", next: "Start the engine, then press the button again." };
const EXPIRED: CodeWords = { what: "This run expired at its idle limit. Nothing was changed.", next: "Start a new run with the file." };
const NOT_READY: CodeWords = { what: "This run cannot do that now. Nothing was changed.", next: "Reload the page to see where the run is." };

const deps = () => ({ home: resolveHome(), env: process.env });

/** The run page again, read fresh, in place of the one the button was pressed on. */
function showRun(runId: string): never {
  redirect(`/runs/${runId}`, RedirectType.replace);
}

/** Starts Inspect: with the sheet picked for a workbook (D45), or none for a CSV or one sheet. */
export async function startInspect(runId: string, sheetIndex: number | null): Promise<RunActionProblem> {
  if (!isRunId(runId) || (sheetIndex !== null && !(Number.isSafeInteger(sheetIndex) && sheetIndex >= 1))) return NOT_READY;
  const result = await continueRun(runId, sheetIndex, deps());
  switch (result.kind) {
    case "started":
    case "needs_sheet":
    case "refused_file":
      // The page shows each of these from the run's records.
      return showRun(runId);
    case "engine_down":
      return ENGINE_DOWN;
    case "no_answer":
      return NO_ANSWER;
    case "expired":
      return EXPIRED;
    case "engine_error":
      return describeCode(result.code);
    case "not_ready":
      return NOT_READY;
  }
}

/** Asks the engine to cancel the running job. The page then shows how the job ended. */
export async function cancelJob(runId: string): Promise<RunActionProblem> {
  if (!isRunId(runId)) return NOT_READY;
  const result = await cancelRun(runId, deps());
  switch (result.kind) {
    case "asked":
      return showRun(runId);
    case "engine_down":
      return ENGINE_DOWN;
    case "no_answer":
      return NO_ANSWER;
    case "engine_error":
      return describeCode(result.code);
    case "not_ready":
      return showRun(runId);
  }
}

const DELETE_WORDS = {
  not_our_page: { what: "This was not asked from PrepGate's own page. Nothing was deleted.", next: "Open the run and use its delete button." },
  unavailable: {
    what: "The engine cannot delete this run safely where it is stored now. Nothing was deleted.",
    next: "Check that PrepGate's folder is on one disk, has free space, holds no links to other folders, and still has its own \"deleting\" folder. If that folder is missing, restart the engine to make it again. Then try again.",
  },
  job_running: { what: "A job is running for this run, so it was not deleted.", next: "Cancel the job first. Then delete the run." },
  busy: { what: "The engine is working on this run, so this press did not delete it.", next: "Wait a moment, reload the page, and try again." },
  // Neither of these two says what became of the run: the engine may have begun before it stopped.
  engine_down: { what: "The engine is not running, so it was not asked to delete this run.", next: "Start the engine, then press the button again." },
  no_answer: { what: "The engine did not answer in time, so whether the run was deleted is not known.", next: "Open the list of runs to see whether this run is still there." },
} satisfies Record<string, CodeWords>;

/**
 * Asks the engine to delete the whole run (D71). Ends on the runs list, which says from the
 * engine's own record whether the run is gone: the address carries only the run id.
 */
export async function deleteRun(runId: string): Promise<RunActionProblem> {
  if (!isFromOwnPage(await headers())) return DELETE_WORDS.not_our_page;
  if (!isRunId(runId)) return NOT_READY;
  const result = await askToDelete(runId, deps());
  switch (result.kind) {
    case "deleted":
    case "unfinished":
    case "not_found":
      // Not found: deleted already, in another tab. The list says so when the record does.
      return redirect(`/?deleted=${runId}`, RedirectType.replace);
    case "engine_error":
      return describeCode(result.code);
    default:
      return DELETE_WORDS[result.kind];
  }
}
