// The readiness cards (slice 4b, spec section 8, D68 to D70): bundle/scores.json as Apply wrote
// it, read into typed results. Pure: parsed JSON in, typed results out.
//
// Rules:
// - The verdict is the engine's. Nothing here scores, sums or decides (D4, D68).
// - Only fields named here are read. Every other field, known or not, never reaches a page.
// - A column is kept by its position only. The `column` text in scores.json is never read: the
//   page joins the name from bundle/columns.json by position (D54), as the review page does.
// - Every field read is a count, a share, a score, a boolean, an id from code or config, or a
//   line of config text. scores.json holds no cell value; if a field ever did, it is not read.
// - One field that does not fit makes the whole file unreadable: no partial card is shown.

import { isRecord } from "@/lib/run-records";
import type { Job } from "@/lib/stage";

const TOKEN = /^[a-z][a-z0-9_]{0,63}$/;
const CHECK_ID = /^[A-Z]{2,5}-\d{3}$/;
const SHA256 = /^[0-9a-f]{64}$/;
const VERSION = /^[0-9A-Za-z.+-]{1,32}$/;
const CONFIG_FILE = /^readiness\/[a-z][a-z0-9_]{0,63}\.yaml$/;
/** A results list longer than this is not a scores file: there are three use cases in v0.1. */
const MAX_RESULTS = 32;

export const VERDICTS = ["ready", "ready_with_fixes", "not_ready"] as const;
export type Verdict = (typeof VERDICTS)[number];
export type Comparison = "at_most" | "at_least" | "equals";
const COMPARISONS = new Set<string>(["at_most", "at_least", "equals"]);

const isCount = (v: unknown): v is number => typeof v === "number" && Number.isSafeInteger(v) && v >= 0;
const isShare = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v) && v >= 0 && v <= 1;
const isNumber = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);
const isToken = (v: unknown): v is string => typeof v === "string" && TOKEN.test(v);
const isCheckId = (v: unknown): v is string => typeof v === "string" && CHECK_ID.test(v);
/**
 * Config text: a gate's name, a title, a cannot-tell line, a needs line. The engine's own rule
 * (engine readiness/config.py `_TEXT`, matched whole): the same characters, 1 to 160 of them.
 */
const CONFIG_TEXT = /^[A-Za-z0-9 ,.()'%/-]{1,160}$/;
export const isConfigText = (v: unknown): v is string => typeof v === "string" && CONFIG_TEXT.test(v);

class Unreadable extends Error {}
const fail = (): never => {
  throw new Unreadable();
};

function need<T>(ok: (v: unknown) => v is T, v: unknown): T {
  return ok(v) ? v : fail();
}
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : fail());
const record = (v: unknown): Record<string, unknown> => (isRecord(v) ? v : fail());
/** An optional field: absent or null reads as null, anything else must fit. */
function optional<T>(ok: (v: unknown) => v is T, v: unknown): T | null {
  return v === undefined || v === null ? null : need(ok, v);
}
const position = (v: unknown): number | null => {
  const p = optional(isCount, v);
  return p === null || p >= 1 ? p : fail();
};

// ---------------------------------------------------------------- types

/** One column a gate or a warning names: its position, and counts or ids about it. */
export interface GateColumn {
  position: number | null;
  role: string | null;
  roleBasis: string | null;
  /** A share the gate measured on this column (check_share). */
  share: number | null;
  fillShare: number | null;
  missing: number | null;
  cellsLostInExport: number | null;
  /** Why this column fails the identifier gate: a code from the engine. */
  reason: string | null;
  keepReasonGiven: boolean | null;
  action: string | null;
  /** person, default, or null when no choice is recorded (protected attributes). */
  choice: string | null;
  actionSource: string | null;
  hits: number | null;
  /** Kept residual-scan hits by PII class token. */
  hitsByClass: [string, number][];
}

export interface GateDetail {
  restsOnDetection: boolean;
  duplicates: number | null;
  keysExamined: number | null;
  keysLostInExport: number | null;
  exportLossesCounted: boolean | null;
  rowsDuplicateOnly: number | null;
  rowsRedactedOnly: number | null;
  rowsDuplicateAndRedacted: number | null;
  rowsAffected: number | null;
  overlapKnown: boolean | null;
  missing: number | null;
  rowsExamined: number | null;
  cellsLostInExport: number | null;
  distinctClasses: number | null;
  /** VAL-030 caps its class count at one more than required: true means "more than", not a count. */
  moreThanRequired: boolean | null;
  classesRequired: number | null;
  /** How a check_share gate takes its share: valid_over_rows, fail_over_examined, or a pass share. */
  shareKind: string | null;
  columnsExamined: number | null;
  protectedColumns: number | null;
  choicesByDefault: number | null;
  freeTextColumns: number | null;
  columns: number | null;
  confirmed: number | null;
  described: number | null;
  suggestedCounted: number | null;
  missingRoles: string[];
  missingRoleGroups: string[][];
  roleBasisNotAccepted: string[];
  /** A check that could not run on a mapped column: the role and the check's reason code. */
  checksNotRun: { role: string | null; checkReason: string | null }[];
  /** Columns kept with a reason whose look-alike hits the gate names and lets pass (D36). */
  hitsKeptWithReason: GateColumn[];
}

export interface Gate {
  id: string;
  name: string;
  kind: string;
  met: boolean;
  reason: string | null;
  measured: number | null;
  threshold: number | null;
  comparison: Comparison | null;
  roleBasis: string | null;
  checkIds: string[];
  columns: GateColumn[];
  detail: GateDetail;
}

export interface Warning {
  id: string;
  kind: string;
  checkIds: string[];
  measured: number | null;
  threshold: number | null;
  positions: (number | null)[];
}

export interface CheckShare {
  checkId: string;
  passShare: number;
  weight: number;
}

export interface ScorePart {
  score: number | null;
  checks: CheckShare[];
  lostPoints: { checkId: string; points: number }[];
  notScored: number;
  covered: number;
  leftOutMasked: number;
}

export interface Result {
  useCase: string;
  title: string;
  config: { file: string; version: string; sha256: string };
  verdict: Verdict;
  verdictReasons: string[];
  /** In the file's order, failed gates first (spec scenario 5). */
  gates: Gate[];
  warnings: Warning[];
  score: { readyMinScore: number; before: ScorePart; after: ScorePart };
  exportMark: string | null;
  cannotTell: { id: string; text: string }[];
  dimensionsCannotTell: string[];
}

export interface Scores {
  results: Result[];
}

// ---------------------------------------------------------------- reading

const tokens = (v: unknown): string[] => list(v).map((t) => need(isToken, t));

function readColumn(v: unknown): GateColumn {
  const c = record(v);
  const byClass = c.hits_by_class === undefined ? {} : record(c.hits_by_class);
  return {
    position: position(c.position),
    role: optional(isToken, c.role),
    roleBasis: optional(isToken, c.role_basis),
    share: optional(isShare, c.share),
    fillShare: optional(isShare, c.fill_share),
    missing: optional(isCount, c.missing),
    cellsLostInExport: optional(isCount, c.cells_lost_in_export),
    reason: optional(isToken, c.reason),
    keepReasonGiven: optional((x): x is boolean => typeof x === "boolean", c.keep_reason_given),
    action: optional(isToken, c.action),
    choice: optional(isToken, c.choice),
    actionSource: optional(isToken, c.action_source),
    hits: optional(isCount, c.hits),
    hitsByClass: Object.entries(byClass).map(([cls, n]) => [need(isToken, cls), need(isCount, n)] as [string, number]),
  };
}

const bool = (v: unknown) => optional((x): x is boolean => typeof x === "boolean", v);

function readDetail(v: unknown): GateDetail {
  const d = record(v);
  return {
    restsOnDetection: d.rests_on === "detection",
    duplicates: optional(isCount, d.duplicates),
    keysExamined: optional(isCount, d.keys_examined),
    keysLostInExport: optional(isCount, d.keys_lost_in_export),
    exportLossesCounted: bool(d.export_losses_counted),
    rowsDuplicateOnly: optional(isCount, d.rows_duplicate_only),
    rowsRedactedOnly: optional(isCount, d.rows_redacted_only),
    rowsDuplicateAndRedacted: optional(isCount, d.rows_duplicate_and_redacted),
    rowsAffected: optional(isCount, d.rows_affected),
    overlapKnown: bool(d.overlap_known),
    missing: optional(isCount, d.missing),
    rowsExamined: optional(isCount, d.rows_examined),
    cellsLostInExport: optional(isCount, d.cells_lost_in_export),
    distinctClasses: optional(isCount, d.distinct_classes),
    moreThanRequired: bool(d.more_than_required),
    classesRequired: optional(isCount, d.classes_required),
    shareKind: optional(isToken, d.share),
    columnsExamined: optional(isCount, d.columns_examined),
    protectedColumns: optional(isCount, d.protected_columns),
    choicesByDefault: optional(isCount, d.choices_by_default),
    freeTextColumns: optional(isCount, d.free_text_columns),
    columns: optional(isCount, d.columns),
    confirmed: optional(isCount, d.confirmed),
    described: optional(isCount, d.described),
    suggestedCounted: optional(isCount, d.suggested_counted),
    missingRoles: d.missing_roles === undefined ? [] : tokens(d.missing_roles),
    missingRoleGroups: d.missing_role_groups === undefined ? [] : list(d.missing_role_groups).map(tokens),
    roleBasisNotAccepted: d.role_basis_not_accepted === undefined ? [] : tokens(d.role_basis_not_accepted),
    checksNotRun:
      d.checks_not_run === undefined
        ? []
        : list(d.checks_not_run).map((x) => {
            const n = record(x);
            return {
              role: optional(isToken, n.role),
              checkReason: optional(isToken, n.check_reason),
            };
          }),
    hitsKeptWithReason: d.columns_with_hits_kept_with_reason === undefined ? [] : list(d.columns_with_hits_kept_with_reason).map(readColumn),
  };
}

function readGate(v: unknown): Gate {
  const g = record(v);
  const comparison = optional((x): x is Comparison => typeof x === "string" && COMPARISONS.has(x), g.comparison);
  return {
    id: need(isToken, g.id),
    name: need(isConfigText, g.name),
    kind: need(isToken, g.kind),
    met: need((x): x is boolean => typeof x === "boolean", g.met),
    reason: optional(isToken, g.reason),
    measured: optional(isNumber, g.measured),
    threshold: optional(isNumber, g.threshold),
    comparison,
    roleBasis: optional(isToken, g.role_basis),
    checkIds: list(g.check_ids).map((c) => need(isCheckId, c)),
    columns: list(g.columns).map(readColumn),
    detail: readDetail(g.detail),
  };
}

function readWarning(v: unknown): Warning {
  const w = record(v);
  return {
    id: need(isToken, w.id),
    kind: need(isToken, w.kind),
    checkIds: list(w.check_ids).map((c) => need(isCheckId, c)),
    measured: optional(isNumber, w.measured),
    threshold: optional(isNumber, w.threshold),
    positions: list(w.columns).map((c) => position(record(c).position)),
  };
}

function readScorePart(v: unknown): ScorePart {
  const s = record(v);
  const score = optional(isNumber, s.score);
  if (score !== null && (score < 0 || score > 100)) fail();
  return {
    score,
    checks: list(s.checks).map((x) => {
      const c = record(x);
      return {
        checkId: need(isCheckId, c.check_id),
        passShare: need(isShare, c.pass_share),
        weight: need(isNumber, c.weight),
      };
    }),
    lostPoints: list(s.lost_points).map((x) => {
      const l = record(x);
      const points = need(isNumber, l.points);
      return points < 0 || points > 100 ? fail() : { checkId: need(isCheckId, l.check_id), points };
    }),
    notScored: list(s.not_scored).length,
    covered: list(s.covered).length,
    leftOutMasked: list(s.left_out_masked).length,
  };
}

function readResult(v: unknown): Result {
  const r = record(v);
  const config = record(r.config);
  const verdict = need((x): x is Verdict => typeof x === "string" && (VERDICTS as readonly string[]).includes(x), r.verdict);
  const gates = list(r.gates).map(readGate);
  const score = record(r.score);
  const readyMin = need(isNumber, score.ready_min_score);
  if (readyMin < 0 || readyMin > 100) fail();
  return {
    useCase: need(isToken, r.use_case),
    title: need(isConfigText, r.title),
    config: {
      file: need((x): x is string => typeof x === "string" && CONFIG_FILE.test(x), config.file),
      version: need((x): x is string => typeof x === "string" && VERSION.test(x), config.version),
      sha256: need((x): x is string => typeof x === "string" && SHA256.test(x), config.sha256),
    },
    verdict,
    verdictReasons: tokens(r.verdict_reasons),
    // A stable partition: the engine already writes failed gates first, in config order.
    gates: [...gates.filter((g) => !g.met), ...gates.filter((g) => g.met)],
    warnings: list(r.warnings).map(readWarning),
    score: {
      readyMinScore: readyMin,
      before: readScorePart(score.before),
      after: readScorePart(score.after),
    },
    exportMark: optional(isToken, r.export_mark),
    cannotTell: list(r.cannot_tell).map((x) => {
      const c = record(x);
      return { id: need(isToken, c.id), text: need(isConfigText, c.text) };
    }),
    dimensionsCannotTell: tokens(r.dimensions_cannot_tell),
  };
}

/** scores.json, or null when it is not one. Never a partial result. */
export function parseScores(raw: unknown): Scores | null {
  try {
    const doc = record(raw);
    if (typeof doc.schema_version !== "string" || !/^1\.\d+$/.test(doc.schema_version)) return null;
    const results = list(doc.results);
    if (results.length === 0 || results.length > MAX_RESULTS) return null;
    return { results: results.map(readResult) };
  } catch (e) {
    if (e instanceof Unreadable) return null;
    throw e;
  }
}

// ---------------------------------------------------------------- what the page shows

/** How the run store found scores.json. */
export type ScoresRead = { kind: "missing" } | { kind: "unreadable" } | { kind: "ok"; scores: Scores };

/**
 * What the readiness page and the run summary show (D63, D68). The cards only after a finished
 * Apply: a running, failed or cancelled Apply may leave a stale or half-written file.
 */
export type ReadinessPanel =
  | { kind: "cards"; scores: Scores }
  | { kind: "unreadable" }
  | { kind: "applying" }
  | { kind: "apply_failed" }
  | { kind: "apply_cancelled" }
  | { kind: "expired" }
  /** run.json or job.json is there and cannot be read: whether Apply has run is not known. */
  | { kind: "state_unreadable" }
  | { kind: "not_applied" };

export function readinessPanel(job: Job | null, expired: boolean, read: ScoresRead): ReadinessPanel {
  if (job?.job === "apply") {
    if (job.state === "running") return { kind: "applying" };
    if (job.state === "failed") return { kind: "apply_failed" };
    if (job.state === "cancelled") return { kind: "apply_cancelled" };
    return read.kind === "ok" ? { kind: "cards", scores: read.scores } : { kind: "unreadable" };
  }
  if (expired) return { kind: "expired" };
  return { kind: "not_applied" };
}

/**
 * A config's needs lines, only for the config that scored this result (fix round 1): the web
 * hashes the bytes it read, and a line shows only when that hash is the one in scores.json.
 * Null when the file changed since the run, or could not be read.
 */
export function boundNeeds(read: { sha256: string; needs: ReadonlyMap<string, string> } | null, result: Result): ReadonlyMap<string, string> | null {
  return read !== null && read.sha256 === result.config.sha256 ? read.needs : null;
}
