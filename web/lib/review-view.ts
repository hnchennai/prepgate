// The review screen's rules (slice 3b-2, D56 to D65). Pure: the GET body
// in, what the page shows and the PUT body out. Shared by the server and the browser.
//
// Rules:
// - HTTP carries positions, never names. Names are joined on the page from the bundle.
// - Every rule of what Apply does is the engine's. The web shows what the GET says and sends what
//   the person chose. Nothing here works out an offered action, a class default or a count.
// - A refusal is shown by its code, in fixed words. Typed text never goes into a message.

import { formatIndianNumber } from "@/lib/format";
import { isRecord } from "@/lib/run-records";
import { expiredSentence } from "@/lib/run-view";

const isCount = (v: unknown): v is number => typeof v === "number" && Number.isSafeInteger(v) && v >= 0;
const isPosition = (v: unknown): v is number => isCount(v) && v >= 1;
const isToken = (v: unknown): v is string => typeof v === "string" && /^[a-z][a-z0-9_]{0,39}$/.test(v);
const CODE = /^[A-Z][A-Z0-9_]{0,63}$/;
// Typed text the engine checked: at most its cap (200), with room for any config. Anything longer
// is not the engine's answer.
const MAX_TEXT = 4000;
const isText = (v: unknown): v is string => typeof v === "string" && v.length <= MAX_TEXT;

// ---------------------------------------------------------------- the GET body

/** `why` codes in the contract's order (D56). */
export const WHY_ORDER = ["pii", "needs_review", "free_text", "protected", "residual"] as const;
export type WhyCode = (typeof WHY_ORDER)[number];

export const ACTIONS = ["token", "partial", "redact", "drop", "keep", "replace_found"] as const;
export type Action = (typeof ACTIONS)[number];

export type NotEditableBecause = "expired" | "job_running" | "applied" | "busy";
const BECAUSE = new Set<string>(["expired", "job_running", "applied", "busy"]);
const BANDS = new Set(["high", "medium", "low"]);

export interface ReviewColumn {
  position: number;
  group: "decision" | "other";
  why: WhyCode[];
  detected_class: string | null;
  pii_class: string | null;
  class_source: "detected" | "confirmed" | null;
  /** The class saved in the review, even when it is the detected one (3b-2 fix round 1, item 2). */
  class_choice: string | null;
  cleared: boolean;
  default_action: Action;
  masking_action: Action;
  action_source: string;
  offered_actions: Action[];
  needs_reason: boolean;
  residual: { cells: number; whole_column: boolean } | null;
  role_suggestion: { role: string; band: "high" | "medium" | "low" } | null;
  role: string | null;
  keep_reason: string | null;
  keep_reason_withheld: boolean;
  description: string | null;
  description_withheld: boolean;
}

export type TextField = "keep_reason" | "description";

export interface Block {
  position: number;
  code: string;
  field: TextField;
}

export interface ReviewSummary {
  columns: number;
  masked: number;
  kept_with_reason: number;
  dropped: number;
  roles_confirmed: number;
}

export interface Review {
  editable: boolean;
  not_editable_because: NotEditableBecause | null;
  outcome_position: number | null;
  columns: ReviewColumn[];
  blocking: Block[];
  summary: ReviewSummary;
}

const isAction = (v: unknown): v is Action => typeof v === "string" && (ACTIONS as readonly string[]).includes(v);
const nullable = <T>(v: unknown, check: (v: unknown) => v is T): v is T | null => v === null || check(v);

function parseColumn(raw: unknown): ReviewColumn | null {
  if (!isRecord(raw) || !isPosition(raw.position)) return null;
  if (raw.group !== "decision" && raw.group !== "other") return null;
  if (!Array.isArray(raw.why) || !nullable(raw.detected_class, isToken) || !nullable(raw.pii_class, isToken)) return null;
  if (raw.class_source !== null && raw.class_source !== "detected" && raw.class_source !== "confirmed") return null;
  if (!nullable(raw.class_choice, isToken)) return null;
  if (typeof raw.cleared !== "boolean" || typeof raw.needs_reason !== "boolean") return null;
  if (!isAction(raw.default_action) || !isAction(raw.masking_action) || !isToken(raw.action_source)) return null;
  if (!Array.isArray(raw.offered_actions) || !raw.offered_actions.every(isAction)) return null;
  if (!nullable(raw.role, isToken) || !nullable(raw.keep_reason, isText) || !nullable(raw.description, isText)) return null;
  if (typeof raw.keep_reason_withheld !== "boolean" || typeof raw.description_withheld !== "boolean") return null;
  let residual: ReviewColumn["residual"] = null;
  if (raw.residual !== null) {
    if (!isRecord(raw.residual) || !isCount(raw.residual.cells) || typeof raw.residual.whole_column !== "boolean") return null;
    residual = { cells: raw.residual.cells, whole_column: raw.residual.whole_column };
  }
  let suggestion: ReviewColumn["role_suggestion"] = null;
  if (raw.role_suggestion !== null) {
    const s = raw.role_suggestion;
    if (!isRecord(s) || !isToken(s.role) || !BANDS.has(s.band as string)) return null;
    suggestion = { role: s.role, band: s.band as "high" | "medium" | "low" };
  }
  return {
    position: raw.position,
    group: raw.group,
    // A code the web does not know is not shown. The contract fixes the five.
    why: WHY_ORDER.filter((code) => (raw.why as unknown[]).includes(code)),
    detected_class: raw.detected_class,
    pii_class: raw.pii_class,
    class_source: raw.class_source,
    class_choice: raw.class_choice,
    cleared: raw.cleared,
    default_action: raw.default_action,
    masking_action: raw.masking_action,
    action_source: raw.action_source,
    offered_actions: [...raw.offered_actions],
    needs_reason: raw.needs_reason,
    residual,
    role_suggestion: suggestion,
    role: raw.role,
    keep_reason: raw.keep_reason,
    keep_reason_withheld: raw.keep_reason_withheld,
    description: raw.description,
    description_withheld: raw.description_withheld,
  };
}

/** The GET body (or a 200 PUT body), checked. Null when it is not one. */
export function parseReview(raw: unknown): Review | null {
  if (!isRecord(raw) || raw.schema !== 1 || typeof raw.editable !== "boolean") return null;
  const because = raw.not_editable_because;
  if (because !== null && !BECAUSE.has(because as string)) return null;
  if (raw.editable !== (because === null)) return null;
  if (!nullable(raw.outcome_position, isPosition) || !Array.isArray(raw.columns) || !Array.isArray(raw.blocking)) return null;
  const columns: ReviewColumn[] = [];
  const seen = new Set<number>();
  for (const entry of raw.columns) {
    const column = parseColumn(entry);
    if (column === null || seen.has(column.position)) return null;
    seen.add(column.position);
    columns.push(column);
  }
  columns.sort((a, b) => a.position - b.position);
  const blocking: Block[] = [];
  for (const b of raw.blocking) {
    if (!isRecord(b) || !isPosition(b.position) || typeof b.code !== "string" || !CODE.test(b.code)) return null;
    if (b.field !== "keep_reason" && b.field !== "description") return null;
    blocking.push({ position: b.position, code: b.code, field: b.field });
  }
  const s = raw.summary;
  if (!isRecord(s) || ![s.columns, s.masked, s.kept_with_reason, s.dropped, s.roles_confirmed].every(isCount)) return null;
  return {
    editable: raw.editable,
    not_editable_because: because as NotEditableBecause | null,
    outcome_position: raw.outcome_position,
    columns,
    blocking,
    summary: {
      columns: s.columns as number,
      masked: s.masked as number,
      kept_with_reason: s.kept_with_reason as number,
      dropped: s.dropped as number,
      roles_confirmed: s.roles_confirmed as number,
    },
  };
}

// ---------------------------------------------------------------- groups and tags (D56)

/** "Needs a decision" first, then every other column. Each in position order. */
export function groupColumns(review: Review): { decision: ReviewColumn[]; other: ReviewColumn[] } {
  return { decision: review.columns.filter((c) => c.group === "decision"), other: review.columns.filter((c) => c.group === "other") };
}

export const orderedWhy = (column: ReviewColumn): WhyCode[] => WHY_ORDER.filter((code) => column.why.includes(code));

/** The tag's word for each why code but `pii`, which shows the class pill. */
export const WHY_WORDS: Record<Exclude<WhyCode, "pii">, string> = {
  needs_review: "Needs review",
  free_text: "Free text",
  protected: "Protected",
  residual: "Residual scan",
};

// ---------------------------------------------------------------- the draft (PUT body)

export interface DraftColumn {
  position: number;
  role: string | null;
  pii_class: string | null;
  masking_action: string | null;
  keep_reason: string | null;
  description: string | null;
}

/** The person's choices, by position, and which column is the outcome. Never changed in place. */
export class Draft {
  constructor(
    readonly outcome: number | null,
    readonly columns: ReadonlyMap<number, Readonly<DraftColumn>>,
  ) {}

  get(position: number): Readonly<DraftColumn> | undefined {
    return this.columns.get(position);
  }
}

const blank = (position: number): DraftColumn => ({ position, role: null, pii_class: null, masking_action: null, keep_reason: null, description: null });

/**
 * What the saved review holds as chosen, from the GET. The engine's own picks are not choices:
 * a class nobody saved (`class_choice` null) and an action the engine chose (any `action_source`
 * but user) are sent as null. A detected class confirmed is a choice (D65), read from
 * `class_choice`. The outcome column carries its description only
 * (D61 as amended).
 */
export function draftFromReview(review: Review): Draft {
  return new Draft(review.outcome_position, new Map(review.columns.map((c) => [c.position, draftColumnOf(review, c)])));
}

/** One column's entry of draftFromReview. */
export function draftColumnOf(review: Review, c: ReviewColumn): DraftColumn {
  if (c.position === review.outcome_position) return { ...blank(c.position), description: c.description };
  return {
    position: c.position,
    role: c.role,
    pii_class: c.class_choice,
    masking_action: c.action_source === "user" ? c.masking_action : null,
    keep_reason: c.keep_reason,
    description: c.description,
  };
}

function edit(draft: Draft, position: number, change: (c: DraftColumn) => DraftColumn, outcomeOk = false): Draft {
  // D61 as amended: the outcome column takes a description and nothing else.
  if (position === draft.outcome && !outcomeOk) return draft;
  const next = new Map(draft.columns);
  next.set(position, change({ ...(draft.get(position) ?? blank(position)) }));
  return new Draft(draft.outcome, next);
}

/** A role id from the dictionary, "none", or null (not confirmed). */
export const withRole = (draft: Draft, position: number, role: string | null) => edit(draft, position, (c) => ({ ...c, role }));

/**
 * A class given or the detected one confirmed (D58, D65), or null for none chosen. The offered
 * actions change with the class, so the action goes back to the default; the row keeps a typed
 * keep reason and says the masking choice was reset.
 */
export const withClass = (draft: Draft, position: number, pii_class: string | null) =>
  edit(draft, position, (c) => ({ ...c, pii_class, masking_action: null, keep_reason: null }));

/**
 * An action chosen, or null for the default. A keep reason goes with Keep only: `reason`, the
 * text the row holds, goes back into the draft when Keep is picked again (item 12).
 */
export const withAction = (draft: Draft, position: number, masking_action: string | null, reason?: string, defaultAction?: string) =>
  edit(draft, position, (c) => ({
    ...c,
    masking_action,
    keep_reason: (masking_action ?? defaultAction) !== "keep" ? null : reason === undefined ? c.keep_reason : reason.trim() === "" ? null : reason,
  }));

/** The action Apply takes on the column: the one chosen, else the default. */
export const actionNow = (column: ReviewColumn, chosen: Readonly<DraftColumn> | undefined) => chosen?.masking_action ?? column.default_action;

/** Typed text as typed. Blank is null. The engine trims it, so the web need not. */
export const withText = (draft: Draft, position: number, field: TextField, text: string) =>
  edit(draft, position, (c) => ({ ...c, [field]: text.trim() === "" ? null : text }), field === "description");

const chosen = (c: DraftColumn) => c.role !== null || c.pii_class !== null || c.masking_action !== null || c.keep_reason !== null || c.description !== null;

/** The PUT body: the whole draft, every column with a choice, in position order. */
export function draftBody(draft: Draft) {
  return {
    schema: 1 as const,
    columns: [...draft.columns.values()]
      .filter(chosen)
      .sort((a, b) => a.position - b.position)
      .map((c) => ({ position: c.position, role: c.role, pii_class: c.pii_class, masking_action: c.masking_action, keep_reason: c.keep_reason, description: c.description, pii_cleared: null })),
  };
}

export type DraftBody = ReturnType<typeof draftBody>;

// ---------------------------------------------------------------- Confirm high-confidence roles (D57, D66)

/**
 * The columns D57's button would set: a high band suggestion and no role in the draft yet. D66:
 * one whose suggested role may be held once (`onceOnly`, from the dictionary) is skipped when
 * another column in the draft holds that role, or two or more such columns are suggested it.
 */
export function planHighRoles(review: Review, draft: Draft, onceOnly: ReadonlySet<string>): { confirm: number[]; skip: number[] } {
  const candidates = review.columns
    .filter((c) => c.position !== review.outcome_position && c.role_suggestion?.band === "high" && c.role_suggestion.role !== "outcome")
    .filter((c) => (draft.get(c.position)?.role ?? null) === null);
  const held = new Set([...draft.columns.values()].map((c) => c.role).filter((r): r is string => r !== null));
  const suggested = new Map<string, number>();
  for (const c of candidates) suggested.set(c.role_suggestion!.role, (suggested.get(c.role_suggestion!.role) ?? 0) + 1);
  const confirm: number[] = [];
  const skip: number[] = [];
  for (const c of candidates) {
    const role = c.role_suggestion!.role;
    const clash = onceOnly.has(role) && (held.has(role) || suggested.get(role)! > 1);
    (clash ? skip : confirm).push(c.position);
  }
  return { confirm, skip };
}

export const highRolePositions = (review: Review, draft: Draft, onceOnly: ReadonlySet<string>) => planHighRoles(review, draft, onceOnly).confirm;

/** Each column the plan confirms takes its suggestion, in one draft. The same draft when none does. */
export function confirmHighRoles(review: Review, draft: Draft, onceOnly: ReadonlySet<string>): { draft: Draft; skipped: number } {
  const { confirm, skip } = planHighRoles(review, draft, onceOnly);
  let next = draft;
  for (const position of confirm) next = withRole(next, position, review.columns.find((c) => c.position === position)!.role_suggestion!.role);
  return { draft: next, skipped: skip.length };
}

/** D66: the one line that says how many columns the button left, and why. */
export const skippedWords = (n: number) =>
  n === 1
    ? "1 column was left for you: its suggested role can be held by one column only."
    : `${formatIndianNumber(n)} columns were left for you: their suggested role can be held by one column only.`;

// ---------------------------------------------------------------- problems (422) and blocks

export interface Problem {
  position: number | null;
  field: string | null;
  code: string;
}

/**
 * A problem with a null position, a null field or a position past the last column is a problem
 * with the whole review, shown once. Every other one goes with its column.
 */
export function splitProblems(problems: readonly Problem[], columnCount: number): { whole: Problem[]; byColumn: Map<number, Problem[]> } {
  const byColumn = new Map<number, Problem[]>();
  let whole = false;
  for (const p of problems) {
    if (p.position === null || p.field === null || p.position > columnCount) {
      whole = true;
      continue;
    }
    byColumn.set(p.position, [...(byColumn.get(p.position) ?? []), p]);
  }
  return { whole: whole ? [{ position: null, field: null, code: "REVIEW_INVALID" }] : [], byColumn };
}

const TEXT_FAULTS: Record<string, { field: TextField; words: string }> = {
  KEEP_NEEDS_REASON: { field: "keep_reason", words: "Keep needs a reason. Type why this column may stay as it is." },
  KEEP_REASON_INVALID: { field: "keep_reason", words: "The reason is too long, or holds a hidden character such as a soft hyphen." },
  KEEP_REASON_HAS_PII: { field: "keep_reason", words: "The reason holds something that looks like an ID. Type it without one." },
  KEEP_REASON_WORDING: { field: "keep_reason", words: "The reason holds a word that claims more than a pre-flight check can. Use other words." },
  DESCRIPTION_INVALID: { field: "description", words: "The description is too long, or holds a hidden character such as a soft hyphen." },
  DESCRIPTION_HAS_PII: { field: "description", words: "The description holds something that looks like an ID. Type it without one." },
  DESCRIPTION_WORDING: { field: "description", words: "The description holds a word that claims more than a pre-flight check can. Use other words." },
};

/** REVIEW_INVALID, by the field it is on. */
const INVALID_FIELD: Record<string, string> = {
  role: "This role was refused. A role that one column may hold cannot go on two, and the outcome role stays on the outcome column.",
  pii_class: "This class was refused. Pick one of the classes listed.",
  masking_action: "This masking action is not offered for the column's class. Pick one of the actions listed.",
  keep_reason: "The outcome column takes no keep reason.",
  description: "The description was refused. Type it again.",
  pii_cleared: "This column cannot be cleared by hand.",
  position: "The web app sent this column twice, or a column the file does not have.",
};

export const WHOLE_REVIEW_WORDS = "The review was not saved. The web app sent a draft the engine does not read. Reload the page and make the change again.";
const FALLBACK_WORDS = "This choice was refused. Change it, or reload the page.";

/** A refusal in fixed words, by its code and field. Never the code, never what was typed. */
export function problemWords(p: Problem): string {
  if (p.position === null || p.field === null) return WHOLE_REVIEW_WORDS;
  if (Object.hasOwn(TEXT_FAULTS, p.code)) return TEXT_FAULTS[p.code]!.words;
  if (p.code === "REVIEW_INVALID" && Object.hasOwn(INVALID_FIELD, p.field)) return INVALID_FIELD[p.field]!;
  return FALLBACK_WORDS;
}

/** Shown in place of a saved text the engine withheld (contract, 3b-1). */
export const WITHHELD_WORDS = "The saved text was refused. Type it again.";

/** Apply is not offered while anything blocks it or the review can no longer change (D59, D62). */
export const applyBlocked = (review: Review) => !review.editable || review.blocking.length > 0;

// ---------------------------------------------------------------- what Apply will do (D63)

export const ACTION_WORDS: Record<Action, { label: string; line: string }> = {
  token: { label: "Token", line: "Apply replaces each value with a token." },
  partial: { label: "Partial mask", line: "Apply masks part of each value." },
  redact: { label: "Redact", line: "Apply redacts every cell of this column." },
  drop: { label: "Drop", line: "Apply empties this column. Its header stays." },
  keep: { label: "Keep", line: "Apply keeps this column as it is." },
  replace_found: { label: "Replace found IDs", line: "Apply replaces each ID found in a cell with a token, and keeps the rest of the text." },
};

const cellsWords = (n: number) => `${formatIndianNumber(n)} ${n === 1 ? "cell" : "cells"}`;
// Each value goes, so the residual scan adds nothing to say.
const WHOLE: ReadonlySet<Action> = new Set(["token", "redact", "drop"]);

/**
 * The column's consequence lines (D63), from `masking_action`, `residual` and `blocking` only. One
 * line says what happens to the column, so two lines never disagree (item 4). No verdict.
 */
export function consequenceLines(column: ReviewColumn, blocking: readonly Block[]): string[] {
  const action = column.masking_action;
  const r = column.residual;
  let line: string = ACTION_WORDS[action].line;
  if (r !== null && !WHOLE.has(action)) {
    if (r.whole_column) line = `Apply redacts this whole column: the residual scan found an ID pattern in ${cellsWords(r.cells)}.`;
    else if (action === "keep") line = `Apply keeps this column, except ${cellsWords(r.cells)} the residual scan redacts.`;
    else line = `${line} The residual scan also redacts ${cellsWords(r.cells)}.`;
  }
  const lines = [line];
  // Item 3: only while Apply would refuse for it, not once a reason is saved.
  if (blocking.some((b) => b.position === column.position && b.code === "KEEP_NEEDS_REASON")) lines.push("Keep needs a typed reason before Apply can start.");
  return lines;
}

// ---------------------------------------------------------------- read-only and the summary

const NOT_EDITABLE: Record<NotEditableBecause, string> = {
  expired: "The review can no longer change.",
  applied: "Apply has started. The review can no longer change.",
  job_running: "A job is running on this run, so the review cannot change now.",
  busy: "The engine is working on this run. Press Check again in a moment to change the review.",
};

/** `whyExpired`: the expired run's own sentence, with the limit its record holds. */
export const notEditableWords = (because: NotEditableBecause, whyExpired: string = expiredSentence(null, null)) =>
  because === "expired" ? `${NOT_EDITABLE.expired} ${whyExpired}` : NOT_EDITABLE[because];

/** The counts of D62's summary, in words. */
export function summaryLines(s: ReviewSummary): { label: string; value: string }[] {
  return [
    { label: "Columns masked", value: formatIndianNumber(s.masked) },
    { label: "Kept with a reason", value: formatIndianNumber(s.kept_with_reason) },
    { label: "Dropped", value: formatIndianNumber(s.dropped) },
    { label: "Roles confirmed", value: `${formatIndianNumber(s.roles_confirmed)} of ${formatIndianNumber(s.columns)} ${s.columns === 1 ? "column" : "columns"}` },
  ];
}

export const RAW_FILE_DELETED = "The raw file is deleted at the end.";

// ---------------------------------------------------------------- the outcome column after Apply

/**
 * The outcome column's protected tag (3b contract note, item 19). Once Apply has finished, the
 * flag Apply wrote to its columns.json (a header keyword keeps it). Before that, null: the screen
 * shows what the GET says. Apply running, failed or cancelled has written no flag to trust.
 */
export function outcomeProtectedShown(job: { job: string; state: string } | null, outcome: number | null, wrote: boolean | undefined): boolean | null {
  if (job === null || outcome === null || job.job !== "apply" || job.state !== "done" || wrote === undefined) return null;
  return wrote;
}
