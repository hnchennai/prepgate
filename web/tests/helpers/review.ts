// GET /runs/{id}/review bodies in the shape of the engine's contract (docs/adr/0001), for a synthetic tape.
// Positions only, as HTTP carries them. Names come from the bundle's columns.json, as the web
// joins them. Synthetic only.

export type ReviewColumnBody = Record<string, unknown> & { position: number };

/** One column of a GET body. A column with no class, kept, nothing chosen. */
export function reviewColumn(position: number, overrides: Record<string, unknown> = {}): ReviewColumnBody {
  return {
    position,
    group: "other",
    why: [],
    detected_class: null,
    pii_class: null,
    class_source: null,
    class_choice: null,
    cleared: true,
    default_action: "keep",
    masking_action: "keep",
    action_source: "not_pii",
    offered_actions: ["redact", "drop", "keep"],
    needs_reason: false,
    residual: null,
    role_suggestion: null,
    role: null,
    keep_reason: null,
    keep_reason_withheld: false,
    description: null,
    description_withheld: false,
    ...overrides,
  };
}

const PAN_COLUMN = {
  group: "decision",
  why: ["pii", "needs_review"],
  detected_class: "pan",
  pii_class: "pan",
  class_source: "detected",
  cleared: false,
  default_action: "token",
  masking_action: "token",
  action_source: "default",
  offered_actions: ["token", "redact", "drop", "keep"],
};

/**
 * Seven columns: an id with a high suggestion, a PAN column flagged for review, an amount with a
 * high suggestion, a date with a medium one, a date of birth (quasi), remarks with residual hits,
 * and the outcome named at upload.
 */
export function reviewBody(overrides: Record<string, unknown> = {}, columns?: ReviewColumnBody[]) {
  return {
    schema: 1,
    editable: true,
    not_editable_because: null,
    outcome_position: 7,
    columns: columns ?? [
      reviewColumn(1, { role_suggestion: { role: "loan_id", band: "high" } }),
      reviewColumn(2, PAN_COLUMN),
      reviewColumn(3, { role_suggestion: { role: "disbursed_amount", band: "high" } }),
      reviewColumn(4, { role_suggestion: { role: "sanction_date", band: "medium" } }),
      reviewColumn(5, {
        group: "decision",
        why: ["pii", "protected"],
        detected_class: "quasi_dob",
        pii_class: "quasi_dob",
        class_source: "detected",
        cleared: false,
        action_source: "default",
      }),
      reviewColumn(6, {
        group: "decision",
        // As the engine shows a free text column: its class is free_text (contract, `pii`).
        why: ["pii", "free_text", "residual"],
        detected_class: "free_text",
        pii_class: "free_text",
        class_source: "detected",
        default_action: "replace_found",
        masking_action: "replace_found",
        action_source: "default",
        offered_actions: ["replace_found", "redact", "drop", "keep"],
        cleared: false,
        residual: { cells: 312, whole_column: false },
      }),
      reviewColumn(7, { role: "outcome", cleared: true }),
    ],
    blocking: [],
    summary: { columns: 7, masked: 1, kept_with_reason: 0, dropped: 0, roles_confirmed: 1 },
    ...overrides,
  };
}

/** The bundle's columns.json for those seven columns, keyed by the safe name as the engine writes it. */
export const REVIEW_NAMES: Record<string, number> = {
  column_001: 1,
  PAN: 2,
  "Disbursed Amt": 3,
  "Sanction Date": 4,
  "Date of Birth": 5,
  collector_remarks: 6,
  converted_flag: 7,
};

export const REVIEW_COLUMNS_JSON = Object.fromEntries(
  Object.entries(REVIEW_NAMES).map(([name, position]) => [name, { position, pii_class: null, pii_cleared: false, pii_basis: [], role: null, protected: false }]),
);

/** Typed text that must never reach a log line, an error message, a URL or a query string. */
export const TYPED_CANARY = "SENTINELTYPEDTEXT8841";
