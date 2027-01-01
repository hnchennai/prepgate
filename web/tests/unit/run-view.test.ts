import { describe, expect, it } from "vitest";
import { runPanel, stepWords, type RunRecords } from "@/lib/run-view";
import type { Job } from "@/lib/stage";

// Criterion 2: the run page's state (D46, scenarios 7 to 10, 2b contract).

const job = (partial: Partial<Job>): Job => ({
  schema: 1,
  job: "inspect",
  state: "running",
  error_code: null,
  started_at: "2026-12-11T10:00:00+00:00",
  finished_at: null,
  step: "detect_pii",
  rows: 100000,
  ...partial,
});
const records = (partial: Partial<RunRecords>): RunRecords => ({
  job: null,
  expired: null,
  sheets: null,
  chosenSheet: null,
  hasRawFile: true,
  bundleFiles: [],
  ...partial,
});
const INSPECTED = ["profile.json", "columns.json", "findings.json", "manifest.json"];

describe("runPanel", () => {
  it("shows a running job with its step and rows", () => {
    expect(runPanel(records({ job: job({}) }))).toEqual({ kind: "running", job: "inspect", step: "detect_pii", rows: 100000, startedAt: "2026-12-11T10:00:00+00:00" });
  });

  it("asks which sheet when the workbook has more than one and no job has started (D45)", () => {
    const sheets = [{ index: 1, name: "Summary", hidden: false }, { index: 2, name: "Loans", hidden: true }];
    expect(runPanel(records({ sheets }))).toEqual({ kind: "pick_sheet", sheets, chosen: null });
  });

  it("fix round 2: a sheet already chosen whose Inspect did not start comes back as the chosen one", () => {
    const sheets = [{ index: 1, name: "Summary", hidden: false }, { index: 2, name: "Loans", hidden: false }];
    expect(runPanel(records({ sheets }))).toEqual({ kind: "pick_sheet", sheets, chosen: null });
    expect(runPanel(records({ sheets, chosenSheet: 2 }))).toEqual({ kind: "pick_sheet", sheets, chosen: 2 });
    // A chosen index the list does not hold is not offered as chosen.
    expect(runPanel(records({ sheets, chosenSheet: 7 }))).toEqual({ kind: "pick_sheet", sheets, chosen: null });
  });

  it("offers to start Inspect for a stored file with one sheet or none, and no job", () => {
    expect(runPanel(records({ sheets: [{ index: 1, name: "Loans", hidden: false }] }))).toEqual({ kind: "not_started", sheetsListed: true });
    expect(runPanel(records({}))).toEqual({ kind: "not_started", sheetsListed: false });
  });

  it.each([null, true, false])("fix round 3: offers nothing on an expired run with no job, raw_deleted %s, raw file still there or not", (rawDeleted) => {
    for (const hasRawFile of [true, false]) expect(runPanel(records({ hasRawFile, expired: { expiredAt: null, idleLimitMinutes: null, rawDeleted } }))).toBeNull();
  });

  it("offers nothing on an expired run with no job: the expired line says why (scenario 8, T1)", () => {
    expect(runPanel(records({ hasRawFile: false, expired: { expiredAt: null, idleLimitMinutes: null, rawDeleted: true } }))).toBeNull();
  });

  it("shows the summary after Inspect, expired or not", () => {
    expect(runPanel(records({ job: job({ state: "done" }), bundleFiles: INSPECTED }))).toEqual({ kind: "inspected" });
    expect(runPanel(records({ job: job({ state: "done" }), hasRawFile: false, expired: { expiredAt: null, idleLimitMinutes: null, rawDeleted: true } }))).toEqual({ kind: "inspected" });
  });

  // Slice 5b: what became of the uploaded file is said once, by the raw file panel (raw-record.test.tsx).
  it("says how a stopped job ended, and whether results are kept", () => {
    expect(runPanel(records({ hasRawFile: false, job: job({ state: "failed", error_code: "WORKBOOK_ENCRYPTED", step: null, rows: null }) }))).toEqual({
      kind: "stopped",
      job: "inspect",
      state: "failed",
      code: "WORKBOOK_ENCRYPTED",
      hasResults: false,
    });
    expect(runPanel(records({ job: job({ state: "cancelled", error_code: "INTERRUPTED" }), bundleFiles: INSPECTED }))).toMatchObject({ kind: "stopped", state: "cancelled", hasResults: true });
  });
});

describe("words", () => {
  it("names each engine step, and never echoes an unknown one", () => {
    expect(stepWords("ingest")).toBe("Reading the file");
    expect(stepWords("check")).toBe("Running checks");
    expect(stepWords("toString")).toBe("Working");
    expect(stepWords(null)).toBe("Working");
  });
});
