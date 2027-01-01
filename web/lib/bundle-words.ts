// Plain words for the profile and checks pages (DESIGN.md section 12: "12,418 rows have no PAN",
// not "PAN completeness 87.6%"). Fixed sentences: a token from the bundle picks a sentence and
// is never printed itself, except a check id and a column name, which the pages show by design.

import { formatIndianNumber, formatShare } from "@/lib/format";
import { foundSomething, type Finding, type FindingUnit, type ProfileRow } from "@/lib/inspect-view";

export const TYPE_WORDS: Record<string, string> = {
  id: "ID",
  code: "Code",
  integer: "Whole number",
  decimal: "Decimal",
  amount: "Amount",
  date: "Date",
  boolean: "Yes or no",
  category: "Category",
  text: "Text",
  free_text: "Free text",
  mixed: "Mixed",
  empty: "Empty",
};

export const typeWords = (type: string | null) => (type === null ? null : (Object.hasOwn(TYPE_WORDS, type) ? TYPE_WORDS[type] : undefined) ?? "Other");

/** Why the engine withheld a statistic (profile.json `status` values). */
const WITHHELD: Record<string, string> = {
  withheld_few_distinct_values: "Withheld: few distinct values",
  withheld_free_text: "Withheld: free text",
  withheld_small_file: "Withheld: small file",
  no_values: "No values",
};

export const withheldWords = (status: string) => (Object.hasOwn(WITHHELD, status) ? WITHHELD[status] : undefined) ?? "Withheld";

/** Why a check did not run or could not count (findings.json `reason`). */
const REASONS: Record<string, string> = {
  not_built: "This check is not built yet. It comes with masking.",
  role_not_mapped: "It needs a column role that is not mapped yet. Roles are set in the column review.",
  outcome_not_named: "It needs an outcome column, and none was named at upload.",
  as_of_missing: "It needs the as-of date, and none was given.",
  nothing_to_examine: "The file had nothing for it to examine.",
  type_not_settled: "The column's type was not clear enough to check.",
  no_usual_length: "The column has no usual length to compare against.",
  spread_not_measurable: "The column's spread could not be measured.",
  withheld_not_cleared: "A figure about this column is withheld: PII detection has not cleared it.",
  withheld_too_few_cells: "A figure about this column is withheld: it has too few cells.",
};

/** True when a check's reason code has its own sentence here. */
export const hasReasonWords = (reason: string) => Object.hasOwn(REASONS, reason);

export const reasonWords = (reason: string | null) => (reason === null ? null : (Object.hasOwn(REASONS, reason) ? REASONS[reason] : undefined) ?? "The engine gave no further reason.");

export type CheckStatus = "passed" | "minor" | "warning" | "not_run" | "not_evaluable";

/** D52, after D39: a pass share under 98% is a Warning; 98% or more with something found is Minor. */
export const MINOR_FROM_PASS_SHARE = 0.98;

/**
 * The status a finding shows (D52). Nothing found: Passed. Something found: Warning under a 98%
 * pass share, or when no share was measured; Minor at 98% or more. Whether a finding fails a gate
 * is the readiness cards' to say (4b), not this page's.
 */
export function checkStatus(f: Finding): CheckStatus {
  if (f.status === "not_run") return "not_run";
  if (f.status === "not_evaluable") return "not_evaluable";
  if (!foundSomething(f)) return "passed";
  return f.passShare !== null && f.passShare >= MINOR_FROM_PASS_SHARE ? "minor" : "warning";
}

export const CHECK_STATUS_WORD: Record<CheckStatus, string> = {
  passed: "Passed",
  minor: "Minor",
  warning: "Warning",
  not_run: "Not run",
  not_evaluable: "Could not check",
};

/** The status word a finding shows. Minor carries the count: "Minor (30)". */
export function statusWords(f: Finding): string {
  const status = checkStatus(f);
  return status === "minor" ? `Minor (${formatIndianNumber(f.count ?? 0)})` : CHECK_STATUS_WORD[status];
}

const UNIT: Record<FindingUnit, [string, string]> = {
  cell: ["cell", "cells"],
  row: ["row", "rows"],
  column: ["column", "columns"],
  file: ["file", "files"],
};

/**
 * I2: a check whose count is not in its unit. TIM-003's unit is column (one finding per date
 * column), but it counts months in the window, as its catalogue measures line says.
 */
const COUNT_NOUN: Record<string, [string, string]> = {
  "TIM-003": ["month", "months"],
};

/** What a finding counted, in words: "30 of 2,001 cells", "None of 2,001 rows". */
export function resultWords(f: Finding): string {
  // I3: a count over nothing was not counted, whichever way the engine wrote it.
  if (f.count === null || f.denominator === 0) return "Not counted";
  if (f.unit === "file") return f.count > 0 ? "Found in the file" : "Not found in the file";
  const noun = Object.hasOwn(COUNT_NOUN, f.checkId) ? COUNT_NOUN[f.checkId]! : UNIT[f.unit];
  const units = (n: number) => `${formatIndianNumber(n)} ${noun[n === 1 ? 0 : 1]}`;
  if (f.denominator === null) return f.count === 0 ? "None found" : units(f.count);
  return f.count === 0 ? `None of ${units(f.denominator)}` : `${formatIndianNumber(f.count)} of ${units(f.denominator)}`;
}

/** N1: the Missing column, as the count and the share: "40 rows missing, 2.0%". */
export function missingWords(row: Pick<ProfileRow, "missing" | "missingRate">): string | null {
  if (row.missing === 0) return "None missing";
  const share = row.missingRate === null ? null : formatShare(row.missingRate);
  if (row.missing === null) return share;
  const count = `${formatIndianNumber(row.missing)} ${row.missing === 1 ? "row" : "rows"} missing`;
  return share === null ? count : `${count}, ${share}`;
}

/** D29: how many total rows were left out of row counts, and which. */
export function leftOutWords(leftOut: { count: number; rows: number[] } | null): string {
  if (leftOut === null) return "The number of total rows left out of row counts could not be read.";
  if (leftOut.count === 0) return "No total rows were found, so no rows were left out of row counts.";
  const shown = leftOut.rows.slice(0, 10).map(formatIndianNumber);
  const more = leftOut.rows.length > shown.length ? `, and ${formatIndianNumber(leftOut.rows.length - shown.length)} more` : "";
  const which = shown.length === 0 ? "" : `: ${leftOut.rows.length === 1 ? "row" : "rows"} ${shown.join(", ")}${more}`;
  return leftOut.count === 1
    ? `1 total row was left out of row counts${which}. The profile still counts it.`
    : `${formatIndianNumber(leftOut.count)} total rows were left out of row counts${which}. The profile still counts them.`;
}

/** Problems first, then what could not be checked, then what passed. Inside each, by consequence. */
const STATUS_ORDER: Record<CheckStatus, number> = { warning: 0, minor: 1, not_evaluable: 2, not_run: 3, passed: 4 };

export function orderFindings(findings: readonly Finding[]): Finding[] {
  return findings
    .map((f, i) => ({ f, i }))
    .sort(
      (a, b) =>
        // I4: Warning before Minor, then the largest count first. Ties keep catalogue order.
        STATUS_ORDER[checkStatus(a.f)] - STATUS_ORDER[checkStatus(b.f)] ||
        (b.f.count ?? 0) - (a.f.count ?? 0) ||
        a.i - b.i,
    )
    .map(({ f }) => f);
}
