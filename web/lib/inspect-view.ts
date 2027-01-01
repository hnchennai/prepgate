// What the run, profile and checks pages show from an Inspect's bundle (bundle/profile.json,
// bundle/columns.json, bundle/findings.json). Pure: parsed JSON in, typed rows out.
//
// Rules (spec AC 4, D21, D26, section 5):
// - Only keys the engine wrote are shown. Nothing is worked out from them: no sums, no shares.
// - No cell value, ever. top_values is never read. Percentiles are read only for a column the
//   profile marks cleared AND columns.json shows as cleared by PII detection. Either missing: none.
// - Text from the bundle is checked for length and hidden characters before it is kept.

import { isRecord } from "@/lib/run-records";

const HIDDEN = /[\p{Cc}\p{Cf}\p{Cs}]/u;
const isCount = (v: unknown): v is number => typeof v === "number" && Number.isSafeInteger(v) && v >= 0;
const isShare = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v) && v >= 0 && v <= 1;
const isName = (v: unknown, max = 256): v is string => typeof v === "string" && v.length > 0 && v.length <= max && !HIDDEN.test(v);
const isToken = (v: unknown): v is string => typeof v === "string" && /^[a-z][a-z0-9_]{0,39}$/.test(v);

// ---------------------------------------------------------------- PII classes

/** The direct identifiers: a column tagged with one of these is "tagged PII" (scenario 1). */
export const DIRECT_PII = ["pan", "aadhaar", "mobile", "email", "ifsc", "bank_account", "name", "address"] as const;

/** The pill's words for each class the engine writes (config/pii). Short tags keep capitals. */
export const PII_LABEL: Record<string, string> = {
  pan: "PAN",
  aadhaar: "Aadhaar",
  mobile: "Mobile",
  email: "Email",
  ifsc: "IFSC",
  bank_account: "Bank account",
  name: "Name",
  address: "Address",
  free_text: "Free text",
  mixed: "Mixed",
  quasi_dob: "Date of birth",
  quasi_pin_code: "PIN code",
  quasi_gender: "Gender",
};

export interface PiiTag {
  /** The engine's class token. */
  pii: string;
  label: string;
  direct: boolean;
}

export interface ColumnPii {
  tag: PiiTag | null;
  /** columns.json says PII detection cleared the column. */
  cleared: boolean;
}

/**
 * columns.json, by column position. A class the web has no words for still shows as a tag,
 * "PII", so a new class is never shown as untagged.
 */
export function parseColumnsPii(raw: unknown): Map<number, ColumnPii> | null {
  if (!isRecord(raw)) return null;
  const byPosition = new Map<number, ColumnPii>();
  for (const entry of Object.values(raw)) {
    if (!isRecord(entry) || !isCount(entry.position) || entry.position < 1) return null;
    const cls = entry.pii_class;
    let tag: PiiTag | null = null;
    if (cls !== null && cls !== undefined) {
      const token = isToken(cls) ? cls : "unknown";
      tag = { pii: token, label: PII_LABEL[token] ?? "PII", direct: (DIRECT_PII as readonly string[]).includes(token) };
    }
    byPosition.set(entry.position, { tag, cleared: entry.pii_cleared === true && tag === null });
  }
  return byPosition;
}

export interface ColumnName {
  /** The engine's name for the column, the key of columns.json: the header, or a safe name. */
  name: string;
  /** columns.json `protected`. After Apply this is what Apply wrote (3b contract note). */
  protected: boolean;
}

/**
 * columns.json, by position: each column's name and protected flag. HTTP carries positions only;
 * the review page joins names here (slice 3b-2). A name too long or with a hidden character is
 * left out, and the page shows the position alone. Null when the file is not a columns file.
 */
export function parseColumnNames(raw: unknown): Map<number, ColumnName> | null {
  if (!isRecord(raw)) return null;
  const byPosition = new Map<number, ColumnName>();
  const seen = new Set<number>();
  for (const [name, entry] of Object.entries(raw)) {
    if (!isRecord(entry) || !isCount(entry.position) || entry.position < 1 || seen.has(entry.position)) return null;
    seen.add(entry.position);
    if (isName(name)) byPosition.set(entry.position, { name, protected: entry.protected === true });
  }
  return byPosition;
}

// ---------------------------------------------------------------- profile

export type Percentiles = { kind: "numbers"; values: Record<Quantile, number> } | { kind: "months"; values: Record<Quantile, string> };
export const QUANTILES = ["p05", "p25", "p50", "p75", "p95"] as const;
export type Quantile = (typeof QUANTILES)[number];

export interface ProfileRow {
  position: number;
  /** The engine's name for the column: the header, or a safe name when the header is not shown. */
  name: string;
  headerShown: boolean;
  type: string | null;
  missingRate: number | null;
  /** How many cells are missing, the engine's `missing` key. */
  missing: number | null;
  /** null: the engine withheld it. undefined: not in the file. */
  distinct: number | null | undefined;
  length: { min: number; max: number } | { withheld: string } | undefined;
  shapes: { top: { shape: string; count: number }[]; withheldRows: number | null; withheldShapes: number | null } | { withheld: string } | undefined;
  pii: PiiTag | null;
  percentiles: Percentiles | null;
}

// The engine's value-free mask: 9 a digit, A and a a letter, a few kept marks, and ? for any
// other character (profile/shapes.py).
const SHAPE = /^[9Aa?.,:/\\\-_@()+#*'& ]{1,128}$/;
const MONTH = /^\d{4}-(0[1-9]|1[0-2])$/;

function readPercentiles(values: unknown): Percentiles | null {
  if (!isRecord(values) || values.status !== "listed") return null;
  const numeric = isRecord(values.numeric) ? values.numeric.quantiles : undefined;
  if (isRecord(numeric) && QUANTILES.every((q) => typeof numeric[q] === "number" && Number.isFinite(numeric[q]))) {
    return { kind: "numbers", values: Object.fromEntries(QUANTILES.map((q) => [q, numeric[q] as number])) as Record<Quantile, number> };
  }
  const dates = isRecord(values.dates) ? values.dates.quantiles : undefined;
  if (isRecord(dates) && QUANTILES.every((q) => typeof dates[q] === "string" && MONTH.test(dates[q] as string))) {
    return { kind: "months", values: Object.fromEntries(QUANTILES.map((q) => [q, dates[q] as string])) as Record<Quantile, string> };
  }
  return null;
}

function readLength(length: unknown): ProfileRow["length"] {
  if (!isRecord(length)) return undefined;
  if (length.status === "listed" && isCount(length.min) && isCount(length.max)) return { min: length.min, max: length.max };
  return isToken(length.status) ? { withheld: length.status } : undefined;
}

function readShapes(shapes: unknown): ProfileRow["shapes"] {
  if (!isRecord(shapes)) return undefined;
  if (shapes.status === "listed" && Array.isArray(shapes.top)) {
    const top: { shape: string; count: number }[] = [];
    for (const entry of shapes.top) {
      // A shape is the engine's value-free mask (9 for a digit, A for a letter). Anything else is dropped.
      if (isRecord(entry) && typeof entry.shape === "string" && SHAPE.test(entry.shape) && isCount(entry.count)) top.push({ shape: entry.shape, count: entry.count });
    }
    return { top, withheldRows: isCount(shapes.withheld_rows) ? shapes.withheld_rows : null, withheldShapes: isCount(shapes.withheld_shapes) ? shapes.withheld_shapes : null };
  }
  return isToken(shapes.status) ? { withheld: shapes.status } : undefined;
}

export interface Profile {
  rows: ProfileRow[];
}

/** profile.json joined with columns.json by position. Null when profile.json is not a profile. */
export function parseProfile(raw: unknown, pii: Map<number, ColumnPii> | null): Profile | null {
  if (!isRecord(raw) || !Array.isArray(raw.columns)) return null;
  const rows: ProfileRow[] = [];
  for (const column of raw.columns) {
    if (!isRecord(column) || !isCount(column.position) || !isName(column.name)) return null;
    const columnPii = pii?.get(column.position);
    // Percentiles need both: the profile cleared the column, and PII detection did too.
    const cleared = column.tier === "cleared" && columnPii?.cleared === true;
    rows.push({
      position: column.position,
      name: column.name,
      headerShown: column.header_shown === true,
      type: isToken(column.inferred_type) ? column.inferred_type : null,
      missingRate: isShare(column.missing_rate) ? column.missing_rate : null,
      missing: isCount(column.missing) ? column.missing : null,
      distinct: isCount(column.distinct_count) ? column.distinct_count : "distinct_count" in column && column.distinct_count === null ? null : undefined,
      length: readLength(column.length),
      shapes: readShapes(column.shapes),
      pii: columnPii?.tag ?? null,
      percentiles: cleared ? readPercentiles(column.values) : null,
    });
  }
  rows.sort((a, b) => a.position - b.position);
  return { rows };
}

/**
 * D58 (slice 3b-2): value statistics only for a column the review shows as cleared. A column a
 * person gave a class is not. Fails closed: with no review state, no column shows them.
 */
export function withReviewCleared(profile: Profile, cleared: ReadonlyMap<number, boolean> | null): Profile {
  return { rows: profile.rows.map((row) => (cleared?.get(row.position) === true ? row : { ...row, percentiles: null })) };
}

// ---------------------------------------------------------------- findings

export type FindingStatus = "ok" | "not_run" | "not_evaluable";
export type FindingUnit = "cell" | "row" | "column" | "file";
export type Severity = "gate_candidate" | "warning" | "info";

export interface Finding {
  checkId: string;
  name: string;
  /** The column the finding is on, or the columns of a group. Empty for a file-wide check. */
  columns: string[];
  /** The first column's position, when the finding is on columns (slice 4b: the row's anchor). */
  position?: number | null;
  count: number | null;
  denominator: number | null;
  passShare: number | null;
  status: FindingStatus;
  unit: FindingUnit;
  severity: Severity;
  reason: string | null;
}

export interface Findings {
  findings: Finding[];
  /** D29: total rows left out of row-level counts, with their source row numbers. */
  leftOut: { count: number; rows: number[] } | null;
  dataRows: number | null;
}

const CHECK_ID = /^[A-Z]{2,5}-\d{3}$/;
const STATUSES = new Set(["ok", "not_run", "not_evaluable"]);
const UNITS = new Set(["cell", "row", "column", "file"]);
const SEVERITIES = new Set(["gate_candidate", "warning", "info"]);

export function parseFindings(raw: unknown): Findings | null {
  if (!isRecord(raw) || !Array.isArray(raw.findings)) return null;
  const findings: Finding[] = [];
  for (const f of raw.findings) {
    if (!isRecord(f) || typeof f.check_id !== "string" || !CHECK_ID.test(f.check_id) || !isName(f.name, 120)) return null;
    if (!STATUSES.has(f.status as string) || !UNITS.has(f.unit as string)) return null;
    // A group finding (findings.py) writes every column in `columns` and only the first in `column`.
    const group = Array.isArray(f.columns) ? f.columns.filter((c): c is string => isName(c)) : [];
    const columns = group.length > 0 ? group : isName(f.column) ? [f.column] : [];
    const firstPosition = Array.isArray(f.positions) && isCount(f.positions[0]) && f.positions[0] >= 1 ? f.positions[0] : null;
    findings.push({
      checkId: f.check_id,
      name: f.name,
      columns,
      position: firstPosition,
      count: isCount(f.count) ? f.count : null,
      denominator: isCount(f.denominator) ? f.denominator : null,
      passShare: isShare(f.pass_share) ? f.pass_share : null,
      status: f.status as FindingStatus,
      unit: f.unit as FindingUnit,
      severity: SEVERITIES.has(f.severity as string) ? (f.severity as Severity) : "info",
      reason: isToken(f.reason) ? f.reason : null,
    });
  }
  const left = raw.total_rows_left_out;
  const leftOut =
    isRecord(left) && isCount(left.count) && Array.isArray(left.source_rows) && left.source_rows.every(isCount) ? { count: left.count, rows: left.source_rows as number[] } : null;
  const dataRows = isRecord(raw.rows) && isCount(raw.rows.data_rows) ? raw.rows.data_rows : null;
  return { findings, leftOut, dataRows };
}

/** A finding found something: it ran and counted at least one failure. */
export const foundSomething = (f: Finding) => f.status === "ok" && f.count !== null && f.count > 0;

// ---------------------------------------------------------------- run summary

export interface InspectSummary {
  columnsProfiled: number | null;
  columnsTaggedPii: number | null;
  checksWithFindings: number | null;
}

/** The three counts the run page shows after Inspect (D46). Each is null when its file is not readable. */
export function summarise(profile: Profile | null, pii: Map<number, ColumnPii> | null, findings: Findings | null): InspectSummary {
  return {
    columnsProfiled: profile ? profile.rows.length : null,
    columnsTaggedPii: pii ? [...pii.values()].filter((c) => c.tag?.direct).length : null,
    checksWithFindings: findings ? new Set(findings.findings.filter(foundSomething).map((f) => f.checkId)).size : null,
  };
}
