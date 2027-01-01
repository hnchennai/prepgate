// A small Inspect bundle in the engine's shapes (profile.json, columns.json, findings.json as the
// engine wrote them for a synthetic tape). Synthetic only. Every place a cell value could hide
// holds a sentinel, so a test can prove no page ever shows one.

export const SENTINELS = ["SENTINELTOPVALUE", "SENTINELNOTCLEARED", "SENTINELPIIQUANT", "424242.5", "1999-07"] as const;

const common = {
  rows: 2001,
  null_marker_count: 0,
  parse_share: 1,
  type_shares: {},
  date_formats: null,
  date_evidence: null,
  xlsx_stored: null,
  role_suggestion: null,
  outcome: false,
  protected: false,
  leakage_suspect: { flag: false, basis: null },
};

export const PROFILE = {
  schema_version: "1.0",
  file: { data_rows: 2001 },
  columns: [
    {
      ...common,
      name: "column_001",
      position: 1,
      header_shown: false,
      tier: "value_free",
      missing: 0,
      missing_rate: 0,
      non_missing: 2001,
      distinct_count: 2001,
      inferred_type: "id",
      length: { status: "listed", min: 1, max: 4 },
      shapes: { status: "listed", top: [{ shape: "9999", count: 999 }, { shape: "999", count: 901 }], withheld_rows: 9, withheld_shapes: 1 },
      // The engine never writes values for a value-free column. If it ever did, none may show.
      values: { status: "listed", numeric: { quantiles: { p05: 424242.5, p25: 424242.5, p50: 424242.5, p75: 424242.5, p95: 424242.5 } }, top_values: ["SENTINELNOTCLEARED"] },
    },
    {
      ...common,
      name: "PAN",
      position: 2,
      header_shown: true,
      tier: "value_free",
      missing: 40,
      missing_rate: 0.019990,
      non_missing: 1961,
      distinct_count: null,
      inferred_type: "code",
      length: { status: "withheld_few_distinct_values", min: null, max: null },
      shapes: { status: "listed", top: [{ shape: "AAAAA9999A", count: 1931 }, { shape: "aaaaa9999a", count: 30 }], withheld_rows: 0, withheld_shapes: 0 },
    },
    {
      ...common,
      name: "Disbursed Amt",
      position: 3,
      header_shown: true,
      tier: "cleared",
      missing: 12,
      missing_rate: 0.005997,
      non_missing: 1989,
      distinct_count: 640,
      inferred_type: "decimal",
      length: { status: "listed", min: 4, max: 9 },
      shapes: { status: "withheld_free_text", top: [], withheld_rows: 1989, withheld_shapes: 0 },
      values: {
        status: "listed",
        numeric: { quantiles: { p05: 27000.0, p25: 61000.0, p50: 160000.0, p75: 520000.0, p95: 1500000.0 } },
        dates: null,
        top_values: [{ value: "SENTINELTOPVALUE", count: 3 }],
        top_values_withheld: 0,
      },
    },
    {
      ...common,
      name: "Sanction Date",
      position: 4,
      header_shown: true,
      tier: "cleared",
      missing: 0,
      missing_rate: 0,
      non_missing: 2001,
      distinct_count: 700,
      inferred_type: "date",
      length: { status: "listed", min: 10, max: 10 },
      shapes: { status: "listed", top: [{ shape: "99-99-9999", count: 2001 }], withheld_rows: 0, withheld_shapes: 0 },
      values: { status: "listed", numeric: null, dates: { quantiles: { p05: "2023-12", p25: "2024-07", p50: "2025-05", p75: "2026-02", p95: "2026-09" } }, top_values: null },
    },
    {
      ...common,
      name: "Date of Birth",
      position: 5,
      header_shown: true,
      // Marked cleared by the profile, but PII detection tagged it: no percentiles (D21).
      tier: "cleared",
      missing: 0,
      missing_rate: 0,
      non_missing: 2001,
      distinct_count: 1500,
      inferred_type: "date",
      length: { status: "listed", min: 10, max: 10 },
      shapes: { status: "listed", top: [{ shape: "99/99/9999", count: 2001 }], withheld_rows: 0, withheld_shapes: 0 },
      values: { status: "listed", dates: { quantiles: { p05: "1999-07", p25: "1999-07", p50: "1999-07", p75: "1999-07", p95: "1999-07" } }, top_values: ["SENTINELPIIQUANT"] },
    },
  ],
};

const col = (position: number, pii_class: string | null, pii_cleared: boolean) => ({ position, pii_class, pii_cleared, pii_basis: [], role: null });

export const COLUMNS = {
  column_001: col(1, null, false),
  PAN: col(2, "pan", false),
  "Disbursed Amt": col(3, null, true),
  "Sanction Date": col(4, null, true),
  "Date of Birth": col(5, "quasi_dob", false),
};

const finding = (overrides: Record<string, unknown>) => ({
  column: null,
  columns: [],
  count: 0,
  denominator: 2001,
  detail: {},
  dimension: "validity",
  family: "format",
  pass_share: 1,
  positions: [],
  reason: null,
  role: null,
  role_basis: null,
  roles: [],
  sample_rows: [17, 9204],
  sample_rows_truncated: false,
  severity: "warning",
  status: "ok",
  unit: "cell",
  ...overrides,
});

export const FINDINGS = {
  schema_version: "1.1",
  stage: "inspect",
  rows: { data_rows: 2001, data_start_row: 2, row_number: "source_row", sample_rows_max: 20 },
  summary: { checks_in_config: 42, checks_ran: 40, findings: 6 },
  total_rows_left_out: { count: 1, source_rows: [2002] },
  findings: [
    finding({ check_id: "STR-001", name: "Blank headers", count: 1, denominator: 5, pass_share: 0.8, unit: "column", dimension: "structure" }),
    finding({ check_id: "EXD-001", name: "Excel scientific notation", column: "PAN", columns: ["PAN"], count: 30, pass_share: 0.985007, severity: "gate_candidate" }),
    finding({ check_id: "VAL-003", name: "Negative amounts", column: "Disbursed Amt", columns: ["Disbursed Amt"], count: 0, pass_share: 1 }),
    finding({ check_id: "UNQ-001", name: "Duplicate loan keys", count: 0, unit: "row", status: "not_evaluable", reason: "role_not_mapped", pass_share: null, denominator: null }),
    finding({ check_id: "PII-001", name: "PAN format", column: "PAN", count: null, status: "not_run", reason: "not_built", pass_share: null, denominator: null }),
    finding({ check_id: "STR-004", name: "Total rows", count: 1, unit: "row", severity: "info", pass_share: 0.9995 }),
  ],
};

/** Writes the three Inspect files into a run folder's bundle/. */
export async function writeBundle(runDir: string, files: { profile?: unknown; columns?: unknown; findings?: unknown } = { profile: PROFILE, columns: COLUMNS, findings: FINDINGS }) {
  const { mkdir, writeFile } = await import("node:fs/promises");
  const path = await import("node:path");
  await mkdir(path.join(runDir, "bundle"), { recursive: true });
  if (files.profile !== undefined) await writeFile(path.join(runDir, "bundle", "profile.json"), JSON.stringify(files.profile));
  if (files.columns !== undefined) await writeFile(path.join(runDir, "bundle", "columns.json"), JSON.stringify(files.columns));
  if (files.findings !== undefined) await writeFile(path.join(runDir, "bundle", "findings.json"), JSON.stringify(files.findings));
}
