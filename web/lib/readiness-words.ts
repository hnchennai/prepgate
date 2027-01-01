// Plain words for the readiness cards (slice 4b, DESIGN.md section 12). Fixed sentences: a code
// from scores.json picks a sentence and is never printed itself. Every gate `reason` code is
// mapped here, in one place, with a fallback that names no data. Column names are not built
// here: the page puts each one, in mono, beside the words for it.

import { hasReasonWords, reasonWords } from "@/lib/bundle-words";
import { formatIndianNumber, formatShare } from "@/lib/format";
import { PII_LABEL } from "@/lib/inspect-view";
import type { Comparison, Gate, GateColumn, Result, Verdict, Warning } from "@/lib/readiness-view";

export const VERDICT_WORD: Record<Verdict, string> = {
  ready: "Ready",
  ready_with_fixes: "Ready with fixes",
  not_ready: "Not ready",
};

const n = formatIndianNumber;
const plural = (count: number, one: string, many: string) => `${n(count)} ${count === 1 ? one : many}`;

/** "a, b and c". */
export function joinWords(items: readonly string[]): string {
  if (items.length <= 1) return items.join("");
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

/**
 * A share on a card. Under 0.1% reads "under 0.1%", never "0.1%": a gate that allows no negative
 * cell must not read as if it allowed a few. Otherwise as the checks page shows a share.
 */
export function shareWords(share: number): string {
  return share > 0 && share < 0.001 ? "under 0.1%" : formatShare(share);
}

/** A score as the engine wrote it, two places. The score never counts up (DESIGN.md section 8). */
export const scoreWords = (score: number) => score.toFixed(2);

/** Points lost, two places. A loss too small for two places reads "under 0.01". */
export const pointsWords = (points: number) => (points > 0 && points < 0.005 ? "under 0.01" : points.toFixed(2));

// ---------------------------------------------------------------- gates

/** Why a gate is not met: one sentence per engine code (score.py, REASON_*). */
const GATE_REASONS: Record<string, string> = {
  below_threshold: "The measured share is under what is needed.",
  above_threshold: "The measured share is over what is allowed.",
  role_not_mapped: "No column holds a role this gate needs.",
  check_not_run: "The check this gate measures could not run on the column.",
  outcome_not_named: "No outcome column was named for this run.",
  direct_identifier_unmasked: "A column this gate examines fails it, for the reason beside the column.",
  protected_choice_missing: "A protected attribute has no masking choice recorded.",
  free_text_action_not_recorded: "A free-text column has no action a person chose in the review.",
  outcome_fewer_classes_than_required: "The outcome has fewer classes than needed.",
  outcome_more_classes_than_required: "The outcome has more classes than needed.",
};

export const UNKNOWN_GATE_REASON = "The gate is not met. This page has no words for the engine's reason.";

/** A gate's reason in words. A check's own reason (a gate on a check that did not run) reads as the checks page says it. */
export function gateReasonWords(reason: string | null): string {
  if (reason !== null && Object.hasOwn(GATE_REASONS, reason)) return GATE_REASONS[reason]!;
  if (reason !== null && hasReasonWords(reason)) return reasonWords(reason)!;
  return UNKNOWN_GATE_REASON;
}

const COMPARISON_WORDS: Record<Comparison, string> = {
  at_most: "at most",
  at_least: "at least",
  equals: "exactly",
};

/** Gate kinds whose measured value and threshold are shares from 0 to 1 (score.py). */
const SHARE_KINDS = new Set(["unique_key", "outcome_filled", "roles_filled", "roles_confirmed_share", "check_share"]);

/**
 * What a gate measured, by kind: a label for the number. A check_share gate is worded by its check
 * and by how it takes its share (score.py `_check_share`): a failing share is not a pass share.
 */
const MEASURE_LABELS: Record<string, string> = {
  direct_identifiers_masked: "Columns that fail",
  protected_choice: "Protected columns with no choice recorded",
  free_text_action: "Free-text columns with no action a person chose",
  outcome_filled: "Rows with an outcome",
  roles_filled: "Lowest fill of these columns",
  roles_confirmed_share: "Columns with a confirmed role or a description",
  outcome_classes: "Classes",
};

/**
 * A check_share gate's words, by check: the measure's label and a column's sentence. `{s}` is the
 * share. Each is written for one share kind and used only with it: a config that takes the share
 * another way gets the share kind's words.
 */
const CHECK_SHARE_WORDS: Record<string, { share: string; measure: string; column: string }> = {
  "VAL-012": { share: "fail_over_examined", measure: "Negative cells: {s} of filled cells", column: "{s} of filled cells negative." },
  "VAL-013": { share: "fail_over_examined", measure: "Negative cells: {s} of filled cells", column: "{s} of filled cells negative." },
  "UNQ-003": { share: "fail_over_examined", measure: "Shared numbers: {s}", column: "{s} of numbers shared by different borrowers." },
  "VAL-022": { share: "valid_over_rows", measure: "Valid numbers: {s} of data rows", column: "{s} of data rows hold a valid number." },
};

/** The same, by share kind, for a check this page has no words for. */
const SHARE_KIND_WORDS: Record<string, { measure: string; column: string }> = {
  valid_over_rows: { measure: "Passing cells: {s} of data rows", column: "{s} of data rows pass." },
  fail_over_examined: { measure: "Failing cells: {s} of cells checked", column: "{s} of cells checked fail." },
};
const PASS_SHARE_WORDS = { measure: "Passing cells: {s} of cells checked", column: "{s} of cells checked pass." };

function checkShareWords(gate: Gate) {
  const check = gate.checkIds[0];
  const kind = gate.detail.shareKind;
  if (check !== undefined && Object.hasOwn(CHECK_SHARE_WORDS, check) && CHECK_SHARE_WORDS[check]!.share === kind) return CHECK_SHARE_WORDS[check]!;
  return kind !== null && Object.hasOwn(SHARE_KIND_WORDS, kind) ? SHARE_KIND_WORDS[kind]! : PASS_SHARE_WORDS;
}

const capitalise = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

/**
 * What a gate measured against what it needs or allows, in words: "Shared numbers: 3.4%. Allowed:
 * at most 2.0%." A bound the gate must stay under reads "Allowed", one it must reach "Needed".
 * Nothing measured still says what is needed.
 */
export function measureWords(gate: Gate): string {
  const { kind, measured, threshold, comparison } = gate;
  if (kind === "outcome_named") return measured !== null && measured >= 1 ? "An outcome column is named." : "No outcome column is named.";
  const isShareKind = SHARE_KINDS.has(kind);
  const value = (x: number) => (isShareKind && x >= 0 && x <= 1 ? shareWords(x) : n(x));
  let bound = "";
  if (threshold !== null && comparison !== null) {
    bound =
      comparison === "at_most"
        ? ` Allowed: ${threshold === 0 ? "none" : `at most ${value(threshold)}`}.`
        : ` Needed: ${COMPARISON_WORDS[comparison]} ${value(threshold)}.`;
  }
  if (measured === null) return `Not measured.${bound}`;
  // VAL-030 writes its class count capped at one more than required: the cap is not a count.
  if (kind === "outcome_classes" && gate.detail.moreThanRequired === true && threshold !== null) return `More than ${n(threshold)} classes.${bound}`;
  let label: string;
  if (kind === "check_share") label = checkShareWords(gate).measure.replace("{s}", value(measured));
  else if (kind === "unique_key") label = `${gate.detail.exportLossesCounted ? "Repeated or emptied keys" : "Repeated keys"}: ${value(measured)}`;
  else label = `${MEASURE_LABELS[kind] ?? "Measured"}: ${value(measured)}`;
  return `${label}.${bound}`;
}

export const RESTS_ON_DETECTION = "Rests on PII detection. It cannot see a column that detection missed.";

/**
 * The protected-attributes gate reads the protected flag, and that flag comes from a column's role:
 * the role suggested from its header and values, or the role a person confirmed (roles/match.py,
 * apply/review.py). PII detection does not set it.
 */
export const RESTS_ON_ROLES = "Rests on the column roles, suggested or confirmed. It cannot see a protected attribute whose role was not found.";

/** What a gate rests on, when it rests on a finder that can miss a column. Null when it does not. */
export function restsOnWords(gate: Gate): string | null {
  if (gate.kind === "protected_choice") return RESTS_ON_ROLES;
  return gate.detail.restsOnDetection ? RESTS_ON_DETECTION : null;
}

/**
 * Why a column fails the identifier gate, by its own reason (score.py `_identifiers`). An
 * identifier column and a free-text column fail for different things. `identifier` is from
 * columns.json: detection gave the column a direct identifier class.
 */
export function identifierNote(column: GateColumn, identifier: boolean): string {
  switch (column.reason) {
    case "residual_hits_kept":
      return `The residual scan found ${hitsWords(column.hitsByClass)} in it, and they were kept.`;
    case "free_text_may_hold_names":
      return "Free text. Found IDs were replaced in it, but it may still hold names.";
    case "no_mask_event":
      return "Its masking has no event in lineage.";
    case "kept":
      if (!identifier) return "Free text kept with no reason given.";
      return column.keepReasonGiven ? "An identifier column kept, with a reason. A reason does not let an identifier column pass." : "An identifier column kept as it is.";
    case "not_masked":
      return identifier ? "An identifier column not tokenised, redacted or dropped." : "Free text not redacted, dropped or with its IDs replaced.";
    default:
      return "Not masked as this gate needs.";
  }
}

/** The identifier gate's failing columns, counted by case, in plain words. Null when none fails. */
function identifierCases(gate: Gate): string | null {
  const order: [string, string, string][] = [
    ["kept", "kept as it is", "kept as they are"],
    ["not_masked", "not masked whole", "not masked whole"],
    ["no_mask_event", "with no masking event in lineage", "with no masking event in lineage"],
    ["free_text_may_hold_names", "of free text that may hold names", "of free text that may hold names"],
    ["residual_hits_kept", "with found IDs kept", "with found IDs kept"],
  ];
  const counts = new Map<string, number>();
  for (const c of gate.columns) counts.set(c.reason ?? "other", (counts.get(c.reason ?? "other") ?? 0) + 1);
  const parts = order.filter(([r]) => counts.has(r)).map(([r, one, many]) => `${plural(counts.get(r)!, "column", "columns")} ${counts.get(r) === 1 ? one : many}`);
  const known = new Set(order.map(([r]) => r));
  const other = [...counts].filter(([r]) => !known.has(r)).reduce((sum, [, c]) => sum + c, 0);
  if (other > 0) parts.push(`${plural(other, "column", "columns")} for another reason`);
  return parts.length === 0 ? null : `Failing: ${joinWords(parts)}.`;
}

const BASIS_WORDS: Record<string, string> = {
  suggested: "role suggested, not confirmed",
  confirmed: "role confirmed in the review",
  detected: "role from detection only",
  run_input: "named at upload",
};

const ACTION_WORDS: Record<string, string> = {
  keep: "Keep",
  drop: "Drop",
  redact: "Redact",
  token: "Token",
  partial: "Partial mask",
  replace_found: "Replace found IDs",
};

const classWords = (cls: string) =>
  cls === "unplaced" ? "not placed in a class" : ((Object.hasOwn(PII_LABEL, cls) ? PII_LABEL[cls] : undefined) ?? "another class");

export function hitsWords(hitsByClass: readonly [string, number][]): string {
  return joinWords(hitsByClass.map(([cls, count]) => `${n(count)} ${classWords(cls)}`));
}

/** What a gate says about one of its columns. `roleLabel` turns a role id into the dictionary's label. */
export function columnNote(gate: Gate, column: GateColumn, roleLabel: (role: string) => string, identifier = true): string {
  const parts: string[] = [];
  const role = column.role === null ? null : roleLabel(column.role);
  const basis = column.roleBasis === null ? null : (BASIS_WORDS[column.roleBasis] ?? null);
  if (role) parts.push(basis ? `${role}, ${basis}.` : `${role}.`);
  switch (gate.kind) {
    case "direct_identifiers_masked":
      parts.push(identifierNote(column, identifier));
      break;
    case "roles_filled":
      if (column.fillShare !== null) parts.push(`${formatShare(column.fillShare)} filled.`);
      if (column.missing) parts.push(`${plural(column.missing, "cell", "cells")} missing.`);
      if (column.cellsLostInExport) parts.push(`${plural(column.cellsLostInExport, "cell", "cells")} emptied in the export.`);
      break;
    case "check_share":
      if (column.share !== null) parts.push(capitalise(checkShareWords(gate).column.replace("{s}", shareWords(column.share))));
      break;
    case "protected_choice": {
      const action = column.action === null ? null : (ACTION_WORDS[column.action] ?? "Another action");
      if (column.choice === null) parts.push("No choice recorded.");
      else if (column.choice === "default") parts.push(`${action ?? "An action"}, by default.`);
      else parts.push(`${action ?? "An action"}, chosen by a person${column.keepReasonGiven ? " with a reason" : ""}.`);
      break;
    }
    case "free_text_action":
      parts.push(column.actionSource === "default" ? "Left at the default action." : "No action chosen in the review.");
      break;
    case "outcome_filled":
      if (column.cellsLostInExport) parts.push(`${plural(column.cellsLostInExport, "cell", "cells")} emptied in the export.`);
      break;
  }
  return parts.join(" ");
}

/** More counts behind a gate, from its detail. Plain sentences, counts only. */
export function factLines(gate: Gate, roleLabel: (role: string) => string): string[] {
  const d = gate.detail;
  const lines: string[] = [];
  if (gate.kind === "unique_key" && d.keysExamined !== null) {
    if (d.exportLossesCounted && d.rowsAffected !== null) {
      const split = [d.rowsDuplicateOnly ?? 0, d.rowsRedactedOnly ?? 0, d.rowsDuplicateAndRedacted ?? 0];
      // The split is left out when every part of it is 0: "0 repeated only, 0 emptied only, 0 both" says nothing.
      const parts = split.some((x) => x > 0) ? `: ${n(split[0]!)} repeated only, ${n(split[1]!)} emptied only, ${n(split[2]!)} both` : "";
      lines.push(`${n(d.rowsAffected)} of ${plural(d.keysExamined, "key", "keys")} are repeated or emptied in the export${parts}.`);
      if (d.overlapKnown === false) lines.push("Keys both repeated and emptied could not be told apart, so none is taken off.");
    } else if (d.duplicates !== null) {
      lines.push(`${n(d.duplicates)} of ${plural(d.keysExamined, "key", "keys")} are repeated.`);
    }
  }
  if (gate.kind === "outcome_filled" && d.rowsExamined !== null && d.missing !== null) {
    const lost = d.cellsLostInExport ? `, and ${n(d.cellsLostInExport)} more were emptied in the export` : "";
    lines.push(`${n(d.missing)} of ${plural(d.rowsExamined, "row", "rows")} have no outcome${lost}.`);
  }
  if (gate.kind === "roles_confirmed_share" && d.columns !== null) {
    lines.push(
      `${n(d.confirmed ?? 0)} of ${plural(d.columns, "column", "columns")} have a confirmed role, and ${n(d.described ?? 0)} more a description.` +
        (d.suggestedCounted ? ` ${n(d.suggestedCounted)} more count by a suggested role.` : ""),
    );
  }
  if (gate.kind === "direct_identifiers_masked") {
    const cases = identifierCases(gate);
    if (cases) lines.push(cases);
    if (d.columnsExamined !== null) lines.push(`${plural(d.columnsExamined, "column", "columns")} examined.`);
  }
  if (gate.kind === "protected_choice" && d.protectedColumns !== null) {
    lines.push(
      d.protectedColumns === 0
        ? "No column is flagged as a protected attribute."
        : `${plural(d.protectedColumns, "protected column", "protected columns")}, ${n(d.choicesByDefault ?? 0)} by the default choice.`,
    );
  }
  if (gate.kind === "free_text_action" && d.freeTextColumns !== null)
    lines.push(d.freeTextColumns === 0 ? "No free-text column." : `${plural(d.freeTextColumns, "free-text column", "free-text columns")}.`);
  if (d.missingRoles.length > 0) lines.push(`No column holds the role ${joinWords(d.missingRoles.map(roleLabel))}.`);
  for (const group of d.missingRoleGroups) lines.push(`No column holds any of ${joinWords(group.map(roleLabel)).replace(/ and ([^,]*)$/, " or $1")}.`);
  if (d.roleBasisNotAccepted.length > 0) lines.push("A role found by detection only does not count here. Confirm it in the review.");
  for (const missing of d.checksNotRun) {
    const why = missing.checkReason === null ? "The engine gave no further reason." : (reasonWords(missing.checkReason) ?? "");
    lines.push(`${missing.role === null ? "A column" : roleLabel(missing.role)}: the check could not run. ${why}`);
  }
  return lines;
}

// ---------------------------------------------------------------- verdict reasons and warnings

export type ReasonLine = { kind: "text"; reason: string; text: string } | { kind: "warning"; warning: Warning };

/** Why a card reads Ready with fixes (D68, criterion 6), from `verdict_reasons`, in its order. */
export function fixReasons(result: Result): ReasonLine[] {
  const out: ReasonLine[] = [];
  for (const reason of result.verdictReasons) {
    if (reason === "score_below_threshold") {
      const score = result.score.after.score;
      out.push({
        kind: "text",
        reason,
        text: `The score after Apply${score === null ? "" : `, ${scoreWords(score)},`} is under the ready line of ${n(result.score.readyMinScore)}.`,
      });
    } else if (reason === "score_not_measurable")
      out.push({
        kind: "text",
        reason,
        text: "The score could not be measured: no weighted check could be counted.",
      });
    else if (reason === "warnings") for (const warning of result.warnings) out.push({ kind: "warning", warning });
    else
      out.push({
        kind: "text",
        reason,
        text: "Another reason this page has no words for.",
      });
  }
  return out;
}

/** Each reason a card reads Ready with fixes, in a few words, for the line under the verdict (round 2 item 2). */
export function reasonShortWords(line: ReasonLine): string {
  if (line.kind === "warning") {
    switch (line.warning.kind) {
      case "protected_choice_default":
        return "protected attributes kept by default";
      case "leakage_suspects":
        return "columns that may leak the outcome";
      case "check_pass_share_below":
        return "a check under its pass line after Apply";
      default:
        return "another warning";
    }
  }
  if (line.reason === "score_below_threshold") return "score under the ready line";
  if (line.reason === "score_not_measurable") return "score not measurable";
  return "another reason";
}

/** "a, b, and c": the line under the verdict lists the reasons with a comma before the last. */
export function listWords(items: readonly string[]): string {
  if (items.length <= 1) return items.join("");
  return `${items.slice(0, -1).join(", ")}, and ${items[items.length - 1]}`;
}

/** A warning's words. Column names and check names are put in by the page. */
export function warningWords(warning: Warning): string {
  switch (warning.kind) {
    case "check_pass_share_below":
      return warning.measured !== null && warning.threshold !== null
        ? `${shareWords(warning.measured)} pass after Apply, under ${shareWords(warning.threshold)}.`
        : "Its pass share after Apply is under the warning line.";
    case "protected_choice_default":
      return `${plural(warning.positions.length, "protected attribute was", "protected attributes were")} kept by the default choice, not by a person:`;
    case "leakage_suspects":
      return `${plural(warning.positions.length, "column", "columns")} may hold facts known only after the outcome:`;
    default:
      return "A warning this page has no words for.";
  }
}

// ---------------------------------------------------------------- score and cannot tell

/** What was left out of the score after Apply, in counts. Null when nothing was. */
export function leftOutOfScoreWords(part: Result["score"]["after"]): string | null {
  const items = [
    part.notScored ? `${plural(part.notScored, "check result", "check results")} that could not be counted` : null,
    part.covered ? `${plural(part.covered, "result", "results")} a more specific check covers` : null,
    part.leftOutMasked ? `${plural(part.leftOutMasked, "result", "results")} on columns masked whole` : null,
  ].filter((x): x is string => x !== null);
  return items.length === 0 ? null : `Left out of the score: ${joinWords(items)}.`;
}

/** The RBI draft's dimensions this file cannot show (spec section 8). Ids from config, in its order. */
export function dimensionsWords(dimensions: readonly string[]): string | null {
  if (dimensions.length === 0) return null;
  return `The RBI draft's data quality dimensions this file cannot show: ${joinWords(dimensions.map((d) => d.replace(/_/g, " ")))}.`;
}

const EXPORT_MARKS: Record<string, string> = {
  not_for_live_outreach: "The masked export is marked not for live outreach.",
};

export const exportMarkWords = (mark: string) =>
  Object.hasOwn(EXPORT_MARKS, mark) ? EXPORT_MARKS[mark]! : "The masked export carries a mark for this use case.";

/** The same mark, short, under the verdict word (fix round 1 item 10). */
const EXPORT_MARK_HEADS: Record<string, string> = {
  not_for_live_outreach: "The masked file is not for live outreach.",
};
export const exportMarkHeadWords = (mark: string) => (Object.hasOwn(EXPORT_MARK_HEADS, mark) ? EXPORT_MARK_HEADS[mark]! : "The masked export carries a mark.");

/** The config's SHA-256 as a card shows it: the first 12 characters. */
export const shortSha = (sha256: string) => sha256.slice(0, 12);

// ---------------------------------------------------------------- before the cards

/** When readiness is scored, one line per state (D63, D68). No verdict is guessed. */
export const PANEL_WORDS = {
  not_applied: "Readiness is scored when Apply finishes. Apply has not run on this run.",
  applying: "Apply is running. Readiness is scored when it finishes. This page updates by itself.",
  apply_failed: "Apply failed, so readiness was not scored. The run page says what failed.",
  apply_cancelled: "Apply was cancelled, so readiness was not scored.",
  state_unreadable: "This run's state could not be read. Nothing was changed. This page tries again by itself.",
  expired: "The run expired before Apply, so readiness was not scored.",
  unreadable: "The readiness results of this run could not be read. Nothing was changed.",
} as const;

/** What to do next when the readiness results cannot be read. */
export const UNREADABLE_NEXT = "Reloading will not help if the file is damaged. The run's other pages still work.";

/** The card's one sentence when its config changed since the run: the needs lines are not shown (fix round 1 item 1). */
export const NEEDS_STALE = "The readiness config cannot be matched to this run, so the 'what it needs' lines are not shown.";

/** The checks page, once Apply has run (D70): before the link, the link's words, after it. */
export const CHECKS_NOTE = [
  "These results are from Inspect, before Apply tidied and masked the file. The ",
  "readiness page",
  " shows the pass share after Apply for each check that lost points.",
] as const;

/** Beside the checks page row a link landed on. */
export const INSPECT_ROW_NOTE = "This is Inspect's result, from before Apply. Apply's masking can empty cells, which the readiness page counts.";
