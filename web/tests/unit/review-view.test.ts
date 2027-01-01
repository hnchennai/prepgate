import { describe, expect, it } from "vitest";
import { expiredSentence } from "@/lib/run-view";
import {
  ACTION_WORDS,
  applyBlocked,
  planHighRoles,
  outcomeProtectedShown,
  skippedWords,
  confirmHighRoles,
  consequenceLines,
  draftBody,
  draftFromReview,
  groupColumns,
  highRolePositions,
  notEditableWords,
  orderedWhy,
  parseReview,
  problemWords,
  splitProblems,
  summaryLines,
  WITHHELD_WORDS,
  withAction,
  withClass,
  withRole,
  withText,
  type Review,
} from "@/lib/review-view";
import { reviewBody, reviewColumn, TYPED_CANARY } from "../helpers/review";

// Slice 3b-2: the review screen's rules, pure. The GET body of the engine's contract in, what the
// page shows and the PUT body out.

/** The contract's own example, as written for slice 3b. */
const CONTRACT_EXAMPLE = {
  schema: 1,
  editable: true,
  not_editable_because: null,
  outcome_position: 41,
  columns: [
    {
      position: 7,
      group: "decision",
      why: ["pii", "needs_review", "free_text", "protected", "residual"],
      detected_class: "aadhaar",
      pii_class: "aadhaar",
      class_source: "detected",
      class_choice: "aadhaar",
      cleared: false,
      default_action: "token",
      masking_action: "token",
      action_source: "default",
      offered_actions: ["token", "redact", "drop", "keep"],
      needs_reason: false,
      residual: { cells: 99980, whole_column: true },
      role_suggestion: { role: "loan_id", band: "high" },
      role: null,
      keep_reason: null,
      keep_reason_withheld: false,
      description: null,
      description_withheld: false,
    },
  ],
  blocking: [{ position: 12, code: "KEEP_NEEDS_REASON", field: "keep_reason" }],
  summary: { columns: 42, masked: 14, kept_with_reason: 1, dropped: 0, roles_confirmed: 38 },
};

const review = (overrides: Record<string, unknown> = {}, columns?: ReturnType<typeof reviewColumn>[]) => parseReview(reviewBody(overrides, columns))!;

describe("parseReview: the GET body (contract)", () => {
  it("reads the contract's example", () => {
    const r = parseReview(CONTRACT_EXAMPLE);
    expect(r).not.toBeNull();
    expect(r!.outcome_position).toBe(41);
    expect(r!.columns[0]!.residual).toEqual({ cells: 99980, whole_column: true });
    expect(r!.blocking).toEqual([{ position: 12, code: "KEEP_NEEDS_REASON", field: "keep_reason" }]);
    expect(r!.summary.roles_confirmed).toBe(38);
  });

  it.each([
    ["another schema", { ...CONTRACT_EXAMPLE, schema: 2 }],
    ["columns not a list", { ...CONTRACT_EXAMPLE, columns: {} }],
    ["a position that is not a whole number", { ...CONTRACT_EXAMPLE, columns: [{ ...CONTRACT_EXAMPLE.columns[0], position: "7" }] }],
    ["a position under 1", { ...CONTRACT_EXAMPLE, columns: [{ ...CONTRACT_EXAMPLE.columns[0], position: 0 }] }],
    ["a repeated position", { ...CONTRACT_EXAMPLE, columns: [CONTRACT_EXAMPLE.columns[0], CONTRACT_EXAMPLE.columns[0]] }],
    ["a typed text that is not text", { ...CONTRACT_EXAMPLE, columns: [{ ...CONTRACT_EXAMPLE.columns[0], description: 7 }] }],
    ["a role that is not a token", { ...CONTRACT_EXAMPLE, columns: [{ ...CONTRACT_EXAMPLE.columns[0], role: "<b>x</b>" }] }],
    ["an action that is not one of the six", { ...CONTRACT_EXAMPLE, columns: [{ ...CONTRACT_EXAMPLE.columns[0], masking_action: "shred" }] }],
    ["editable not a boolean", { ...CONTRACT_EXAMPLE, editable: "yes" }],
    ["a reason word it does not know", { ...CONTRACT_EXAMPLE, editable: false, not_editable_because: "tired" }],
    ["no summary", { ...CONTRACT_EXAMPLE, summary: null }],
    ["a blocking entry with no position", { ...CONTRACT_EXAMPLE, blocking: [{ position: null, code: "KEEP_NEEDS_REASON", field: "keep_reason" }] }],
  ])("refuses a body with %s", (_label, body) => {
    expect(parseReview(body)).toBeNull();
  });

  it("drops a why code it does not know, and keeps the rest", () => {
    const r = parseReview({ ...CONTRACT_EXAMPLE, columns: [{ ...CONTRACT_EXAMPLE.columns[0], why: ["pii", "shiny"] }] });
    expect(r!.columns[0]!.why).toEqual(["pii"]);
  });

  it("puts the columns in position order", () => {
    const r = parseReview(reviewBody({}, [reviewColumn(3), reviewColumn(1), reviewColumn(2)]));
    expect(r!.columns.map((c) => c.position)).toEqual([1, 2, 3]);
  });
});

describe("groups and why tags (D56)", () => {
  it("puts Needs a decision first, then every other column, each in position order", () => {
    const { decision, other } = groupColumns(review());
    expect(decision.map((c) => c.position)).toEqual([2, 5, 6]);
    expect(other.map((c) => c.position)).toEqual([1, 3, 4, 7]);
  });

  it("shows why tags in the contract's order, whatever order they came in", () => {
    const col = review({}, [reviewColumn(1, { group: "decision", why: ["residual", "protected", "pii", "free_text", "needs_review"] })]).columns[0]!;
    expect(orderedWhy(col)).toEqual(["pii", "needs_review", "free_text", "protected", "residual"]);
  });
});

describe("the draft (PUT body, contract)", () => {
  it("starts from what the GET shows as chosen, and nothing the engine chose", () => {
    const r = review({}, [
      reviewColumn(1, { role: "loan_id", description: "Internal number" }),
      reviewColumn(2, { pii_class: "aadhaar", detected_class: "pan", class_source: "confirmed", class_choice: "aadhaar", masking_action: "keep", action_source: "user", keep_reason: "A reason", needs_reason: true }),
      reviewColumn(3, { pii_class: "pan", detected_class: "pan", class_source: "detected", masking_action: "token", action_source: "default" }),
      // Fix round 1, item 2: the detected class, confirmed. class_source stays "detected".
      reviewColumn(5, { pii_class: "pan", detected_class: "pan", class_source: "detected", class_choice: "pan" }),
      reviewColumn(4, { role: "none" }),
      reviewColumn(7, { role: "outcome", description: "Converted within 90 days" }),
    ]);
    const draft = draftFromReview(r);
    expect(draft.get(1)).toEqual({ position: 1, role: "loan_id", pii_class: null, masking_action: null, keep_reason: null, description: "Internal number" });
    expect(draft.get(2)).toEqual({ position: 2, role: null, pii_class: "aadhaar", masking_action: "keep", keep_reason: "A reason", description: null });
    expect(draft.get(3)).toEqual({ position: 3, role: null, pii_class: null, masking_action: null, keep_reason: null, description: null });
    expect(draft.get(4)?.role).toBe("none");
    expect(draft.get(5)?.pii_class).toBe("pan");
    // D61 as amended: the outcome column's entry carries its description and nothing else.
    expect(draft.get(7)).toEqual({ position: 7, role: null, pii_class: null, masking_action: null, keep_reason: null, description: "Converted within 90 days" });
  });

  it("sends the whole draft: every column with a choice, in position order, pii_cleared null", () => {
    let draft = draftFromReview(review());
    draft = withRole(draft, 4, "sanction_date");
    draft = withRole(draft, 1, "loan_id");
    expect(draftBody(draft)).toEqual({
      schema: 1,
      columns: [
        { position: 1, role: "loan_id", pii_class: null, masking_action: null, keep_reason: null, description: null, pii_cleared: null },
        { position: 4, role: "sanction_date", pii_class: null, masking_action: null, keep_reason: null, description: null, pii_cleared: null },
      ],
    });
  });

  it("does not change the draft it was given", () => {
    const draft = draftFromReview(review());
    withRole(draft, 1, "loan_id");
    expect(draft.get(1)?.role).toBeNull();
  });

  it("a class change drops the action and the keep reason, so the new class takes its default", () => {
    let draft = draftFromReview(review());
    draft = withAction(draft, 2, "keep");
    draft = withText(draft, 2, "keep_reason", "A reason");
    draft = withClass(draft, 2, "aadhaar");
    expect(draft.get(2)).toMatchObject({ pii_class: "aadhaar", masking_action: null, keep_reason: null });
  });

  it("an action other than keep drops the keep reason", () => {
    let draft = draftFromReview(review());
    draft = withAction(draft, 2, "keep");
    draft = withText(draft, 2, "keep_reason", "A reason");
    draft = withAction(draft, 2, "redact");
    expect(draft.get(2)).toMatchObject({ masking_action: "redact", keep_reason: null });
  });

  it("an empty typed text is sent as null", () => {
    let draft = draftFromReview(review());
    draft = withText(draft, 3, "description", "   ");
    expect(draft.get(3)?.description).toBeNull();
  });

  it("never gives the outcome column a role, class or action", () => {
    let draft = draftFromReview(review());
    draft = withRole(draft, 7, "loan_id");
    draft = withClass(draft, 7, "pan");
    draft = withAction(draft, 7, "drop");
    draft = withText(draft, 7, "keep_reason", "x");
    expect(draft.get(7)).toEqual({ position: 7, role: null, pii_class: null, masking_action: null, keep_reason: null, description: null });
  });
});

const NO_ONCE: ReadonlySet<string> = new Set();

describe("Confirm high-confidence roles (D57)", () => {
  it("sets the suggestion on every high band column whose role is still null, and only those", () => {
    const r = review();
    let draft = draftFromReview(r);
    expect(highRolePositions(r, draft, NO_ONCE)).toEqual([1, 3]);
    draft = confirmHighRoles(r, draft, NO_ONCE).draft;
    expect(draft.get(1)?.role).toBe("loan_id");
    expect(draft.get(3)?.role).toBe("disbursed_amount");
    // Medium is confirmed one at a time.
    expect(draft.get(4)?.role).toBeNull();
  });

  it("leaves a role already set, even to none", () => {
    const r = review();
    let draft = withRole(draftFromReview(r), 1, "none");
    draft = withRole(draft, 3, "income");
    expect(highRolePositions(r, draft, NO_ONCE)).toEqual([]);
    expect(confirmHighRoles(r, draft, NO_ONCE).draft).toBe(draft);
  });

  it("never sets the outcome role, nor touches the outcome column", () => {
    const r = review({}, [reviewColumn(1, { role_suggestion: { role: "outcome", band: "high" } }), reviewColumn(7, { role: "outcome", role_suggestion: { role: "loan_id", band: "high" } })]);
    expect(highRolePositions(r, draftFromReview(r), NO_ONCE)).toEqual([]);
  });
});

describe("refused saves and what blocks Apply, in plain words", () => {
  it("shows a problem with no position, no field, or a position past the last column once, as a problem with the whole review", () => {
    const { whole, byColumn } = splitProblems(
      [
        { position: null, field: null, code: "REVIEW_INVALID" },
        { position: 3, field: null, code: "REVIEW_INVALID" },
        { position: 99, field: "role", code: "REVIEW_INVALID" },
        { position: 2, field: "description", code: "DESCRIPTION_HAS_PII" },
        { position: 2, field: "role", code: "REVIEW_INVALID" },
      ],
      7,
    );
    expect(whole).toHaveLength(1);
    expect(byColumn.get(2)?.map((p) => p.field)).toEqual(["description", "role"]);
    expect([...byColumn.keys()]).toEqual([2]);
  });

  it.each([
    ["KEEP_NEEDS_REASON", "keep_reason"],
    ["KEEP_REASON_INVALID", "keep_reason"],
    ["KEEP_REASON_HAS_PII", "keep_reason"],
    ["KEEP_REASON_WORDING", "keep_reason"],
    ["DESCRIPTION_INVALID", "description"],
    ["DESCRIPTION_HAS_PII", "description"],
    ["DESCRIPTION_WORDING", "description"],
    ["REVIEW_INVALID", "role"],
    ["REVIEW_INVALID", "pii_class"],
    ["REVIEW_INVALID", "masking_action"],
    ["REVIEW_INVALID", "keep_reason"],
    ["REVIEW_INVALID", "description"],
    ["REVIEW_INVALID", "pii_cleared"],
    ["REVIEW_INVALID", "position"],
  ])("%s on %s has its own fixed sentence", (code, field) => {
    const words = problemWords({ position: 2, field, code });
    expect(words).toMatch(/^[A-Z].*\.$/);
    expect(words).not.toContain(code);
    expect(words).not.toContain(TYPED_CANARY);
  });

  it("gives an unknown code a fixed sentence, never the code", () => {
    expect(problemWords({ position: 2, field: "role", code: "SOMETHING_NEW" })).not.toContain("SOMETHING_NEW");
  });

  it("tells the three typed-text faults apart", () => {
    const words = ["KEEP_REASON_INVALID", "KEEP_REASON_HAS_PII", "KEEP_REASON_WORDING"].map((code) => problemWords({ position: 1, field: "keep_reason", code }));
    expect(new Set(words).size).toBe(3);
  });

  it("says a withheld saved text was refused", () => {
    expect(WITHHELD_WORDS).toBe("The saved text was refused. Type it again.");
  });

  it("Apply is blocked while blocking is not empty, or the review cannot change", () => {
    expect(applyBlocked(review())).toBe(false);
    expect(applyBlocked(review({ blocking: [{ position: 2, code: "KEEP_NEEDS_REASON", field: "keep_reason" }] }))).toBe(true);
    expect(applyBlocked(review({ editable: false, not_editable_because: "expired" }))).toBe(true);
  });
});

describe("what Apply will do to each column (D63)", () => {
  const col = (overrides: Record<string, unknown>) => review({}, [reviewColumn(1, overrides)]).columns[0]!;
  const few = { cells: 3, whole_column: false };
  const all = { cells: 99980, whole_column: true };

  // Fix round 1, item 4: one line per column, never two that disagree.
  it.each([
    ["token", null, ["Apply replaces each value with a token."]],
    ["partial", null, ["Apply masks part of each value."]],
    ["redact", null, ["Apply redacts every cell of this column."]],
    ["drop", null, ["Apply empties this column. Its header stays."]],
    ["keep", null, ["Apply keeps this column as it is."]],
    ["replace_found", null, ["Apply replaces each ID found in a cell with a token, and keeps the rest of the text."]],
    ["keep", few, ["Apply keeps this column, except 3 cells the residual scan redacts."]],
    ["keep", { cells: 1, whole_column: false }, ["Apply keeps this column, except 1 cell the residual scan redacts."]],
    ["keep", all, ["Apply redacts this whole column: the residual scan found an ID pattern in 99,980 cells."]],
    ["replace_found", few, ["Apply replaces each ID found in a cell with a token, and keeps the rest of the text. The residual scan also redacts 3 cells."]],
    ["replace_found", all, ["Apply redacts this whole column: the residual scan found an ID pattern in 99,980 cells."]],
    ["token", few, ["Apply replaces each value with a token."]],
    ["redact", all, ["Apply redacts every cell of this column."]],
    ["drop", few, ["Apply empties this column. Its header stays."]],
  ] as const)("%s with residual %j", (action, residual, lines) => {
    expect(consequenceLines(col({ masking_action: action, residual }), [])).toEqual(lines);
  });

  it("covers every action, each with no residual and with one", () => {
    for (const action of Object.keys(ACTION_WORDS)) {
      expect(consequenceLines(col({ masking_action: action, residual: null }), [])).toEqual([ACTION_WORDS[action as keyof typeof ACTION_WORDS].line]);
      const lines = consequenceLines(col({ masking_action: action, residual: few }), []);
      expect(lines).toHaveLength(1);
      expect(lines[0]).toMatch(/^Apply /);
    }
  });

  it("says a keep needs a reason only while blocking lists it (item 3)", () => {
    const keep = col({ masking_action: "keep", action_source: "user", needs_reason: true, keep_reason: "Branch phones" });
    expect(consequenceLines(keep, [])).not.toContain("Keep needs a typed reason before Apply can start.");
    expect(consequenceLines(keep, [{ position: 1, code: "KEEP_NEEDS_REASON", field: "keep_reason" }])).toContain("Keep needs a typed reason before Apply can start.");
    expect(consequenceLines(keep, [{ position: 2, code: "KEEP_NEEDS_REASON", field: "keep_reason" }])).not.toContain("Keep needs a typed reason before Apply can start.");
  });

  it("shows no verdict, score or gate", () => {
    const text = consequenceLines(col({ residual: few, needs_reason: true }), [{ position: 1, code: "KEEP_NEEDS_REASON", field: "keep_reason" }]).join(" ");
    expect(text).not.toMatch(/\b(ready|score|gate|verdict)\b/i);
  });
});

describe("Confirm high-confidence roles skips the clashing columns (D66, item 5)", () => {
  const ONCE = new Set(["loan_id", "disbursed_amount", "sanction_date", "customer_id"]);
  const high = (role: string) => ({ role_suggestion: { role, band: "high" } });

  it("skips a high suggestion for a once-only role another column already holds", () => {
    const r = review({ outcome_position: null }, [reviewColumn(1, high("loan_id")), reviewColumn(2, { role: "loan_id" }), reviewColumn(3, high("disbursed_amount"))]);
    const plan = planHighRoles(r, draftFromReview(r), ONCE);
    expect(plan).toEqual({ confirm: [3], skip: [1] });
    const { draft, skipped } = confirmHighRoles(r, draftFromReview(r), ONCE);
    expect(draft.get(1)?.role).toBeNull();
    expect(draft.get(3)?.role).toBe("disbursed_amount");
    expect(skipped).toBe(1);
  });

  it("skips every column when two or more are suggested the same once-only role", () => {
    const r = review({ outcome_position: null }, [reviewColumn(1, high("loan_id")), reviewColumn(2, high("loan_id")), reviewColumn(3, high("customer_id"))]);
    expect(planHighRoles(r, draftFromReview(r), ONCE)).toEqual({ confirm: [3], skip: [1, 2] });
  });

  it("never skips a role that may be held many times", () => {
    const r = review({ outcome_position: null }, [reviewColumn(1, high("remarks")), reviewColumn(2, high("remarks")), reviewColumn(3, { role: "remarks" })]);
    expect(planHighRoles(r, draftFromReview(r), ONCE)).toEqual({ confirm: [1, 2], skip: [] });
  });

  it("says how many it left and why, in one line", () => {
    expect(skippedWords(2)).toBe("2 columns were left for you: their suggested role can be held by one column only.");
    expect(skippedWords(1)).toBe("1 column was left for you: its suggested role can be held by one column only.");
  });
});

describe("the outcome column's protected tag (item 19)", () => {
  it("shows what the GET says until Apply has finished, then what Apply wrote", () => {
    expect(outcomeProtectedShown(null, 7, false)).toBeNull();
    expect(outcomeProtectedShown({ job: "inspect", state: "done" }, 7, true)).toBeNull();
    for (const state of ["queued", "running", "failed", "cancelled"]) expect(outcomeProtectedShown({ job: "apply", state }, 7, false)).toBeNull();
    expect(outcomeProtectedShown({ job: "apply", state: "done" }, 7, false)).toBe(false);
    // A header keyword set it: Apply kept it, so it stays.
    expect(outcomeProtectedShown({ job: "apply", state: "done" }, 7, true)).toBe(true);
    expect(outcomeProtectedShown({ job: "apply", state: "done" }, 7, undefined)).toBeNull();
    expect(outcomeProtectedShown({ job: "apply", state: "done" }, null, true)).toBeNull();
  });
});

describe("the keep reason waits in the row (item 12)", () => {
  it("goes back into the draft when the person picks Keep again", () => {
    let draft = draftFromReview(review());
    draft = withAction(draft, 2, "keep", "Firm PANs, not customers");
    expect(draft.get(2)?.keep_reason).toBe("Firm PANs, not customers");
    draft = withAction(draft, 2, "token", "Firm PANs, not customers");
    expect(draft.get(2)?.keep_reason).toBeNull();
    draft = withAction(draft, 2, "keep", "Firm PANs, not customers");
    expect(draft.get(2)?.keep_reason).toBe("Firm PANs, not customers");
    expect(withAction(draft, 2, "keep", "   ").get(2)?.keep_reason).toBeNull();
  });
});

describe("read-only (D59) and the summary (D62)", () => {
  it("uses the run page's expired sentence, word for word", () => {
    expect(notEditableWords("expired")).toBe("The review can no longer change. This run has expired. Apply is not offered. To mask this file, start a new run with it.");
    expect(notEditableWords("expired")).toContain(expiredSentence(null, null));
  });

  it("says Apply has started, never that it finished", () => {
    expect(notEditableWords("applied")).toContain("Apply has started");
    expect(notEditableWords("applied")).not.toMatch(/finish/i);
  });

  it.each([
    ["job_running", "A job is running on this run, so the review cannot change now."],
    ["busy", "The engine is working on this run. Press Check again in a moment to change the review."],
  ] as const)("says why for %s", (because, words) => {
    expect(notEditableWords(because)).toBe(words);
  });

  it("lists the four counts of D62", () => {
    const r: Review = review({ summary: { columns: 42, masked: 14, kept_with_reason: 1, dropped: 0, roles_confirmed: 38 } });
    expect(summaryLines(r.summary)).toEqual([
      { label: "Columns masked", value: "14" },
      { label: "Kept with a reason", value: "1" },
      { label: "Dropped", value: "0" },
      { label: "Roles confirmed", value: "38 of 42 columns" },
    ]);
  });
});

// Criterion 15 at the source: the review's files never log, and never build an address from
// anything but the run id. Typed text has no way into a log line, a URL or a query string.
import { read, rel, WEB } from "../helpers/source";
import path from "node:path";

describe("the review's source writes no log line and builds no address from typed text", () => {
  const FILES = [
    path.join(WEB, "lib", "review-view.ts"),
    path.join(WEB, "lib", "server", "review.ts"),
    path.join(WEB, "lib", "server", "dictionary.ts"),
    path.join(WEB, "app", "runs", "[runId]", "review", "actions.ts"),
    path.join(WEB, "app", "runs", "[runId]", "review", "page.tsx"),
    path.join(WEB, "app", "runs", "[runId]", "review", "review-screen.tsx"),
  ];
  const LOGS = /\bconsole\.|process\.(stdout|stderr)|\bthrow new Error\(/;
  const ADDRESS = /URLSearchParams|searchParams|[?&][a-z_]+=\$\{|router\.(push|replace)|window\.location/;
  // Every template address in these files: only the run id goes in it.
  const TEMPLATE_PATHS = /`(\/runs\/[^`]*)`/g;

  it.each(FILES.map((f) => [rel(f), f]))("%s has no log call and no query string", (_name, file) => {
    const text = read(file);
    expect(text.match(LOGS)).toBeNull();
    expect(text.match(ADDRESS)).toBeNull();
    for (const [, address] of text.matchAll(TEMPLATE_PATHS)) expect(address!.replace(/\$\{runId\}/g, "")).not.toContain("${");
  });

  it("control: each pattern finds what it looks for", () => {
    expect("console.log(draft)".match(LOGS)).not.toBeNull();
    expect('throw new Error("bad")'.match(LOGS)).not.toBeNull();
    expect("`/runs/${runId}?note=${text}`".match(ADDRESS)).not.toBeNull();
    expect(["`/runs/${runId}/review?x=${typed}`"].flatMap((t) => [...t.matchAll(TEMPLATE_PATHS)]).map(([, a]) => a!.replace(/\$\{runId\}/g, ""))[0]).toContain("${");
  });
});
