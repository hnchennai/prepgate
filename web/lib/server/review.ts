import "server-only";
import { isRunId } from "@/lib/run-id";
import { ACTIONS, parseReview, type DraftBody, type Problem, type Review } from "@/lib/review-view";
import { callEngine, engineCode, type EngineAnswer } from "./engine";

type Env = Readonly<Record<string, string | undefined>>;

// The review routes of the engine (slice 3b-1), from the server only.
// Every answer is mapped by its status and code. The engine's sentence is never passed on, and
// typed text (Keep reason, description) goes in the PUT body only: never in an address, a log
// line or a result's words.

export type ReviewRead =
  | { kind: "ok"; review: Review }
  /** 409: no Inspect of this run has finished, or the run id is not one. */
  | { kind: "not_ready" }
  /** 500, or a body off the contract's shape. */
  | { kind: "unreadable" }
  | { kind: "engine_down" }
  | { kind: "no_answer" };

export type SaveResult =
  | { kind: "saved"; review: Review }
  /** 422 REVIEW_INVALID: nothing was written. Each problem by position, field and code. */
  | { kind: "refused"; problems: Problem[] }
  /** 409: the review can no longer change. The review read again, or null when it could not be. */
  | { kind: "read_only"; review: Review | null }
  /** The draft was not one the contract allows. The engine was not asked. */
  | { kind: "invalid" }
  | { kind: "engine_down" }
  /** No answer in time: whether the engine saved is not known. */
  | { kind: "no_answer" }
  | { kind: "failed"; code: string };

export type ApplyResult =
  | { kind: "started" }
  /** 409 REVIEW_INCOMPLETE: the saved review has a choice Apply would refuse. Read again to show it. */
  | { kind: "incomplete"; review: Review | null }
  /** Any other refusal, with its code, and the review read again. */
  | { kind: "refused"; code: string | null; review: Review | null }
  | { kind: "engine_down" }
  | { kind: "no_answer" };

// The most columns a file may have (config/ingest/ingest.yaml) and so the most entries a draft
// can hold. Typed text: far above the engine's cap (200), which the engine checks itself.
const MAX_COLUMNS = 1000;
const MAX_TEXT = 4000;
/** The engine's PUT body cap (MAX_REVIEW_BODY_BYTES, ADR 0001 item 32), in UTF-8 bytes. */
export const MAX_DRAFT_BYTES = 4 * 1024 * 1024;
const ENTRY_KEYS = ["position", "role", "pii_class", "masking_action", "keep_reason", "description", "pii_cleared"];
const PROBLEM_FIELDS = new Set(["position", ...ENTRY_KEYS]);
const MAX_PROBLEMS = 10_000;
const CODE = /^[A-Z][A-Z0-9_]{0,63}$/;

const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);
const isToken = (v: unknown) => typeof v === "string" && /^[a-z][a-z0-9_]{0,39}$/.test(v);
const hasExactly = (v: Record<string, unknown>, keys: readonly string[]) => Object.keys(v).length === keys.length && keys.every((k) => Object.hasOwn(v, k));

/**
 * A draft from the browser, checked against the contract's shape and rebuilt from its known keys
 * only. Null when it is not one. The engine checks every choice itself; this keeps anything else
 * from reaching it.
 */
export function checkDraft(input: unknown): DraftBody | null {
  if (!isRecord(input) || !hasExactly(input, ["schema", "columns"]) || input.schema !== 1) return null;
  if (!Array.isArray(input.columns) || input.columns.length > MAX_COLUMNS) return null;
  const seen = new Set<number>();
  const columns: DraftBody["columns"] = [];
  for (const e of input.columns) {
    if (!isRecord(e) || !hasExactly(e, ENTRY_KEYS)) return null;
    const { position, role, pii_class, masking_action, keep_reason, description, pii_cleared } = e;
    if (typeof position !== "number" || !Number.isSafeInteger(position) || position < 1 || position > MAX_COLUMNS || seen.has(position)) return null;
    seen.add(position);
    if ((role !== null && !isToken(role)) || (pii_class !== null && !isToken(pii_class))) return null;
    if (masking_action !== null && !(ACTIONS as readonly unknown[]).includes(masking_action)) return null;
    for (const text of [keep_reason, description]) if (text !== null && !(typeof text === "string" && text.length <= MAX_TEXT)) return null;
    if (pii_cleared !== null) return null;
    columns.push({
      position,
      role: role as string | null,
      pii_class: pii_class as string | null,
      masking_action: masking_action as string | null,
      keep_reason: keep_reason as string | null,
      description: description as string | null,
      pii_cleared: null,
    });
  }
  const body: DraftBody = { schema: 1, columns };
  // Fix round 1, item 15: a draft the engine would refuse as too large (413) is not sent.
  if (new TextEncoder().encode(JSON.stringify(body)).length > MAX_DRAFT_BYTES) return null;
  return body;
}

const route = (runId: string) => `/runs/${runId}/review`;

/** GET /runs/{id}/review. */
export async function readReview(runId: string, env: Env = process.env, options: { timeoutMs?: number } = {}): Promise<ReviewRead> {
  if (!isRunId(runId)) return { kind: "not_ready" };
  const answer = await callEngine("GET", route(runId), env, options);
  if (!answer.reached) return notReached(answer);
  if (answer.status === 409) return { kind: "not_ready" };
  if (answer.status !== 200) return { kind: "unreadable" };
  const review = parseReview(answer.body);
  return review ? { kind: "ok", review } : { kind: "unreadable" };
}

function notReached(answer: Extract<EngineAnswer, { reached: false }>): { kind: "engine_down" } | { kind: "no_answer" } {
  return answer.why === "timed_out" ? { kind: "no_answer" } : { kind: "engine_down" };
}

/** The problems of a 422, each held to the contract: a position or null, a known field or null, a code. */
function readProblems(body: Record<string, unknown> | null): Problem[] | null {
  if (body?.error_code !== "REVIEW_INVALID" || !Array.isArray(body.problems) || body.problems.length > MAX_PROBLEMS) return null;
  return body.problems.map((p): Problem => {
    if (!isRecord(p)) return { position: null, field: null, code: "REVIEW_INVALID" };
    const position = typeof p.position === "number" && Number.isSafeInteger(p.position) && p.position >= 1 ? p.position : null;
    const known = typeof p.field === "string" && PROBLEM_FIELDS.has(p.field) && typeof p.code === "string" && CODE.test(p.code);
    // A field or a code that is not one the contract names: a problem with the whole review.
    return known ? { position, field: p.field as string, code: p.code as string } : { position, field: null, code: "REVIEW_INVALID" };
  });
}

/** PUT /runs/{id}/review with the whole draft. A 409 reads the review again: it is read-only now. */
export async function saveReview(runId: string, input: unknown, env: Env = process.env, options: { timeoutMs?: number } = {}): Promise<SaveResult> {
  const draft = checkDraft(input);
  if (!isRunId(runId) || draft === null) return { kind: "invalid" };
  const answer = await callEngine("PUT", route(runId), env, { ...options, body: JSON.stringify(draft) });
  if (!answer.reached) return notReached(answer);
  if (answer.status === 200) {
    const review = parseReview(answer.body);
    return review ? { kind: "saved", review } : { kind: "failed", code: "UNEXPECTED_ERROR" };
  }
  if (answer.status === 422) {
    const problems = readProblems(answer.body);
    return problems ? { kind: "refused", problems } : { kind: "failed", code: engineCode(answer.body) };
  }
  if (answer.status === 409) {
    const again = await readReview(runId, env, options);
    return { kind: "read_only", review: again.kind === "ok" ? again.review : null };
  }
  return { kind: "failed", code: engineCode(answer.body) };
}

/** POST /runs/{id}/apply (changed in 3b-1). Any refusal reads the review again, so the page shows why. */
export async function startApply(runId: string, env: Env = process.env, options: { timeoutMs?: number } = {}): Promise<ApplyResult> {
  if (!isRunId(runId)) return { kind: "refused", code: null, review: null };
  const answer = await callEngine("POST", `/runs/${runId}/apply`, env, options);
  if (!answer.reached) return notReached(answer);
  if (answer.status === 202) return { kind: "started" };
  const code = engineCode(answer.body);
  const again = await readReview(runId, env, options);
  const review = again.kind === "ok" ? again.review : null;
  if (answer.status === 409 && code === "REVIEW_INCOMPLETE") return { kind: "incomplete", review };
  return { kind: "refused", code, review };
}
