// What the run page shows below the stepper (D46, scenarios 7 to 10), from the run's records.
// Pure: the page renders whatever this returns.

import { describeCode, type CodeWords } from "@/lib/error-codes";
import { pastLimitWords, type RawFileView } from "@/lib/raw-record";
import type { Expired, Sheet } from "@/lib/run-records";
import type { Job } from "@/lib/stage";

export interface RunRecords {
  job: Job | null;
  /** job.json is there and cannot be read. */
  jobUnreadable?: boolean;
  expired: Expired | null;
  sheets: Sheet[] | null;
  /** sheet_index in inputs.json: the sheet picked for this run, once written (S1). */
  chosenSheet: number | null;
  hasRawFile: boolean;
  /** raw/ is there and cannot be read. */
  rawUnreadable?: boolean;
  bundleFiles: readonly string[];
}

export type RunPanel =
  /** job.json is there and cannot be read: nothing is offered, and the page keeps trying. */
  | { kind: "job_unreadable" }
  /** A job is running: live refresh, the engine step and rows, Cancel. */
  | { kind: "running"; job: Job["job"]; step: string | null; rows: number | null; startedAt: string }
  /**
   * A workbook with more than one sheet and no job yet (D45). `chosen` is the sheet already
   * written for this run whose Inspect call did not start: it is the only one that can run.
   */
  | { kind: "pick_sheet"; sheets: Sheet[]; chosen: number | null }
  /**
   * The file is stored and Inspect has not started: the engine was down or refused the call.
   * `sheetsListed` is false when no sheets.json was written: the listing failed (500) or never
   * ran, and Start Inspect lists the sheets again first.
   */
  | { kind: "not_started"; sheetsListed: boolean }
  /** No job, no file, not expired: nothing can run. */
  | { kind: "no_file" }
  /** Inspect is done: the short summary and the links to Profile and Checks. */
  | { kind: "inspected" }
  /** Apply is done. Its screens come in a later slice. */
  | { kind: "applied" }
  /** The job failed or was cancelled. Words come from the code (lib/error-codes.ts). */
  | {
      kind: "stopped";
      job: Job["job"];
      state: "failed" | "cancelled";
      code: string | null;
      hasResults: boolean;
    }
  | null;

const INSPECT_RESULTS = ["profile.json", "columns.json", "findings.json"];

export function hasInspectResults(bundleFiles: readonly string[]): boolean {
  return INSPECT_RESULTS.every((name) => bundleFiles.includes(name));
}

export function runPanel(r: RunRecords): RunPanel {
  const { job } = r;
  if (r.jobUnreadable) return { kind: "job_unreadable" };
  if (job?.state === "running") return { kind: "running", job: job.job, step: job.step, rows: job.rows, startedAt: job.started_at };
  if (job?.state === "failed" || job?.state === "cancelled") {
    return { kind: "stopped", job: job.job, state: job.state, code: job.error_code, hasResults: hasInspectResults(r.bundleFiles) };
  }
  if (job?.state === "done") return job.job === "apply" ? { kind: "applied" } : { kind: "inspected" };
  // No job yet. An expired run has no file left: the expired line says so, and nothing is offered.
  if (r.expired) return null;
  // Whether the file is there is not known: the raw file panel says so, and nothing is offered.
  if (r.rawUnreadable) return null;
  if (!r.hasRawFile) return { kind: "no_file" };
  if (r.sheets && r.sheets.length > 1) {
    const chosen = r.sheets.some((s) => s.index === r.chosenSheet) ? r.chosenSheet : null;
    return { kind: "pick_sheet", sheets: r.sheets, chosen };
  }
  return { kind: "not_started", sheetsListed: r.sheets !== null };
}

/**
 * What a screen reader is told as a job runs and ends (D77): the page updates in place, so without
 * it a job ends in silence. A stopped job is an alert on the page already.
 */
export function jobWords(panel: RunPanel): string {
  if (panel?.kind === "running") return panel.job === "inspect" ? "Inspect is running." : "Apply is running.";
  if (panel?.kind === "inspected") return "Inspect is done.";
  return panel?.kind === "applied" ? "Apply is done." : "";
}

/** The engine step now running, in words (2b contract). An unknown step reads as plain "Working". */
export const STEP_WORDS: Record<string, string> = {
  ingest: "Reading the file",
  detect_pii: "Finding PII",
  profile: "Profiling columns",
  check: "Running checks",
};

export function stepWords(step: string | null): string {
  return (step !== null && Object.hasOwn(STEP_WORDS, step) ? STEP_WORDS[step] : undefined) ?? "Working";
}

const RAW_DELETE_CODES = new Set(["RAW_DELETE_FAILED", "RAW_DELETE_UNCONFIRMED"]);

/** Why a job stopped and what to do next, agreeing with the uploaded file's record (slice 5b). */
export function stoppedWords(panel: Extract<RunPanel, { kind: "stopped" }>, raw: RawFileView | null): CodeWords {
  const word = panel.job === "inspect" ? "Inspect" : "Apply";
  const next = "Start a new run to check the file again.";
  if (panel.state === "cancelled" && panel.code === null) return { what: `${word} was stopped before it finished.`, next };
  if (panel.code !== null && RAW_DELETE_CODES.has(panel.code) && (raw?.kind === "deleted" || raw?.kind === "several")) {
    return { what: "The engine had not confirmed that the uploaded file was deleted when the job ended. It has confirmed it since.", next };
  }
  return describeCode(panel.code);
}

/**
 * Why a run expired, from its recorded times. A done Inspect whose raw/ is empty expires at the next
 * sweep, before its limit. Every other run expires past its limit only.
 */
function expiredWhy(expired: Expired | null, job: Job | null): string {
  if (expired === null) return "This run has expired.";
  const { expiredAt, idleLimitMinutes: minutes } = expired;
  if (job?.job === "inspect" && job.state === "done" && expiredAt !== null && minutes !== null) {
    const waited = Date.parse(expiredAt) - Date.parse(job.finished_at ?? "");
    if (waited < minutes * 60_000) return "The uploaded file was no longer there to mask.";
  }
  return pastLimitWords(minutes);
}

/** What an expired run offers: nothing (scenario 8, D59). The run, review and readiness pages say it. */
export const expiredSentence = (expired: Expired | null, job: Job | null) =>
  `${expiredWhy(expired, job)} Apply is not offered. To mask this file, start a new run with it.`;

/**
 * The expired line of the 2b contract, agreeing with the raw file's record (slice 5b): it says
 * deleted only when a record says the engine deleted it and no file is there, and says that the
 * file is there when it is.
 */
export function expiredWords(expired: Expired, raw: RawFileView | null): string {
  if (raw?.kind === "deleted" || raw?.kind === "several") return "Expired, raw file deleted";
  if (raw?.kind === "still_there") return "Expired, raw file still in the run folder";
  if (raw === null || raw.kind === "unknown") return "Expired, raw file could not be confirmed deleted";
  return expired.rawDeleted === null ? "Expired, raw file deletion not confirmed yet" : "Expired, raw file no longer in the run folder";
}

/** S2: the engine took no answer back in time. It may have acted, so nothing is claimed. */
export const NO_ANSWER: CodeWords = {
  what: "The engine did not answer in time, so whether it acted is not known.",
  next: "Reload the page to see where the run is.",
};

const START_PROBLEMS: Record<string, CodeWords> = {
  WEB_ENGINE_DOWN: {
    what: "The engine was not running when the file was stored, so Inspect did not start.",
    next: "Start the engine, then press Start Inspect.",
  },
  WEB_NO_ANSWER: {
    what: "The engine did not answer in time, so whether Inspect started is not known.",
    next: "Reload the page to see where the run is.",
  },
};

const TOKEN = /^[A-Z][A-Z0-9_]{0,63}$/;

/**
 * S6: why Inspect did not start, from the token the upload carried to the run page. The web's
 * own two tokens, or an engine code, which picks a fixed sentence. Anything else shows nothing.
 */
export function startProblem(token: string | string[] | undefined): CodeWords | null {
  if (typeof token !== "string" || !TOKEN.test(token)) return null;
  return Object.hasOwn(START_PROBLEMS, token) ? START_PROBLEMS[token]! : describeCode(token);
}
