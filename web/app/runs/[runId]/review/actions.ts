"use server";

import { redirect } from "next/navigation";
import { describeCode, type CodeWords } from "@/lib/error-codes";
import type { Problem, Review } from "@/lib/review-view";
import { isRunId } from "@/lib/run-id";
import { readReview, saveReview, startApply } from "@/lib/server/review";

// The review page's two presses (slice 3b-2): save the whole draft (D59), and start Apply (D62).
// Each answer is mapped to fixed words on this side. Typed text reaches the engine in the PUT body
// only: it is never logged, never put in a result and never put in an address.

export type SaveOutcome =
  | { kind: "saved"; review: Review }
  | { kind: "refused"; problems: Problem[] }
  | { kind: "read_only"; review: Review | null }
  | { kind: "failed"; words: CodeWords };

export type CheckOutcome = { kind: "read"; review: Review } | { kind: "failed"; words: CodeWords };

export type ApplyOutcome = { kind: "incomplete"; review: Review | null } | { kind: "refused"; words: CodeWords; review: Review | null } | { kind: "failed"; words: CodeWords };

const SAVE_ENGINE_DOWN: CodeWords = { what: "The engine is not running. Nothing was saved.", next: "Start the engine, then press Save again." };
const SAVE_NO_ANSWER: CodeWords = { what: "The engine did not answer in time, so whether it saved is not known.", next: "Press Save again. It sends the whole review, so saving twice is safe." };
const SAVE_INVALID: CodeWords = { what: "The web app could not send this review. Nothing was saved.", next: "Reload the page and make the change again." };
const APPLY_ENGINE_DOWN: CodeWords = { what: "The engine is not running. Apply did not start.", next: "Start the engine, then press Apply again." };
const APPLY_NO_ANSWER: CodeWords = { what: "The engine did not answer in time, so whether Apply started is not known.", next: "Open the run page to see where the run is." };
const CHECK_ENGINE_DOWN: CodeWords = { what: "The engine is not running, so the review could not be read again.", next: "Start the engine, then press Check again." };
const CHECK_NO_ANSWER: CodeWords = { what: "The engine did not answer in time.", next: "Press Check again." };
const CHECK_UNREAD: CodeWords = { what: "The review could not be read again.", next: "Reload the page." };
const APPLY_NOT_NOW: CodeWords = { what: "Apply did not start. The engine cannot run it on this run now.", next: "Reload the page to see where the run is." };

export async function saveReviewDraft(runId: string, draft: unknown): Promise<SaveOutcome> {
  if (!isRunId(runId)) return { kind: "failed", words: SAVE_INVALID };
  const result = await saveReview(runId, draft);
  switch (result.kind) {
    case "saved":
    case "refused":
    case "read_only":
      return result;
    case "invalid":
      return { kind: "failed", words: SAVE_INVALID };
    case "engine_down":
      return { kind: "failed", words: SAVE_ENGINE_DOWN };
    case "no_answer":
      return { kind: "failed", words: SAVE_NO_ANSWER };
    case "failed":
      return { kind: "failed", words: describeCode(result.code) };
  }
}

/** Starts Apply. Once it has started, the run page shows it running. */
export async function applyReview(runId: string): Promise<ApplyOutcome> {
  if (!isRunId(runId)) return { kind: "failed", words: APPLY_NOT_NOW };
  const result = await startApply(runId);
  switch (result.kind) {
    case "started":
      return redirect(`/runs/${runId}`);
    case "incomplete":
      return { kind: "incomplete", review: result.review };
    case "refused":
      return { kind: "refused", words: result.code === "HTTP_CONFLICT" || result.code === null ? APPLY_NOT_NOW : describeCode(result.code), review: result.review };
    case "engine_down":
      return { kind: "failed", words: APPLY_ENGINE_DOWN };
    case "no_answer":
      return { kind: "failed", words: APPLY_NO_ANSWER };
  }
}

/** Item 22: reads the review again, for a page made read-only by a state that passes (busy, a job). */
export async function checkReviewAgain(runId: string): Promise<CheckOutcome> {
  if (!isRunId(runId)) return { kind: "failed", words: CHECK_UNREAD };
  const result = await readReview(runId);
  switch (result.kind) {
    case "ok":
      return { kind: "read", review: result.review };
    case "engine_down":
      return { kind: "failed", words: CHECK_ENGINE_DOWN };
    case "no_answer":
      return { kind: "failed", words: CHECK_NO_ANSWER };
    case "not_ready":
    case "unreadable":
      return { kind: "failed", words: CHECK_UNREAD };
  }
}
