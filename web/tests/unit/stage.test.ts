import { describe, expect, it } from "vitest";
import { deriveStage, STEP_NAMES, type Job } from "@/lib/stage";

const INSPECT_FILES = ["profile.json", "findings.json", "columns.json", "manifest.json", "lineage.jsonl"];
const APPLY_FILES = [
  ...INSPECT_FILES,
  "findings_before.json",
  "findings_after.json",
  "dataset.parquet",
  "masked.csv",
  "scores.json",
  "evidence_pack.pdf",
];

function job(partial: Partial<Job>): Job {
  return {
    schema: 1,
    job: "inspect",
    state: "running",
    error_code: null,
    started_at: "2026-10-31T08:52:00Z",
    finished_at: null,
    step: null,
    rows: null,
    ...partial,
  };
}

const statuses = (stage: ReturnType<typeof deriveStage>) => stage.steps.map((s) => s.status);

describe("deriveStage", () => {
  it("names the five steps in pipeline order", () => {
    expect(STEP_NAMES).toEqual(["Upload", "Profile", "Mask", "Score", "Evidence"]);
  });

  it("starts at Upload when nothing is there", () => {
    const stage = deriveStage({ hasRawFile: false, job: null, bundleFiles: [] });
    expect(statuses(stage)).toEqual(["next", "todo", "todo", "todo", "todo"]);
    expect(stage.current).toEqual({ name: "Upload", status: "next" });
  });

  it("moves to Profile once a file is uploaded", () => {
    const stage = deriveStage({ hasRawFile: true, job: null, bundleFiles: [] });
    expect(statuses(stage)).toEqual(["done", "next", "todo", "todo", "todo"]);
  });

  it("shows Profile running while Inspect runs", () => {
    const stage = deriveStage({ hasRawFile: true, job: job({}), bundleFiles: [] });
    expect(stage.current).toEqual({ name: "Profile", status: "running" });
  });

  it("shows Profile failed when Inspect failed", () => {
    const stage = deriveStage({
      hasRawFile: true,
      job: job({ state: "failed", error_code: "UNEXPECTED_ERROR", finished_at: "2026-10-31T08:53:00Z" }),
      bundleFiles: [],
    });
    expect(statuses(stage)).toEqual(["done", "failed", "todo", "todo", "todo"]);
  });

  it("shows Profile cancelled when Inspect was cancelled", () => {
    const stage = deriveStage({ hasRawFile: true, job: job({ state: "cancelled" }), bundleFiles: [] });
    expect(stage.current).toEqual({ name: "Profile", status: "cancelled" });
  });

  it("waits at Mask, ready for review, after Inspect is done (D43)", () => {
    const stage = deriveStage({
      hasRawFile: true,
      job: job({ state: "done", finished_at: "2026-10-31T08:53:00Z" }),
      bundleFiles: INSPECT_FILES,
    });
    expect(statuses(stage)).toEqual(["done", "done", "review", "todo", "todo"]);
    expect(stage.current).toEqual({ name: "Mask", status: "review" });
  });

  it("keeps Next for the other waiting steps", () => {
    expect(deriveStage({ hasRawFile: true, job: null, bundleFiles: [] }).current).toEqual({ name: "Profile", status: "next" });
  });

  it("shows Mask running while Apply runs", () => {
    const stage = deriveStage({ hasRawFile: true, job: job({ job: "apply" }), bundleFiles: INSPECT_FILES });
    expect(statuses(stage)).toEqual(["done", "done", "running", "todo", "todo"]);
  });

  it("shows a failed Apply on Mask, the first step it covers, even when Mask files exist", () => {
    const stage = deriveStage({
      hasRawFile: false,
      job: job({ job: "apply", state: "failed", error_code: "UNEXPECTED_ERROR" }),
      bundleFiles: [...INSPECT_FILES, "dataset.parquet", "masked.xlsx"],
    });
    expect(statuses(stage)).toEqual(["done", "done", "failed", "todo", "todo"]);
    expect(stage.current).toEqual({ name: "Mask", status: "failed" });
  });

  it("marks every step done after Apply, with the raw file deleted", () => {
    const stage = deriveStage({ hasRawFile: false, job: job({ job: "apply", state: "done" }), bundleFiles: APPLY_FILES });
    expect(statuses(stage)).toEqual(["done", "done", "done", "done", "done"]);
    expect(stage.current).toEqual({ name: "Evidence", status: "done" });
  });

  it("does not count a later file when an earlier step is missing", () => {
    const stage = deriveStage({ hasRawFile: true, job: null, bundleFiles: ["scores.json", "evidence_pack.pdf"] });
    expect(statuses(stage)).toEqual(["done", "next", "todo", "todo", "todo"]);
  });

  it("shows a running Inspect on Profile even when Profile is already done", () => {
    const stage = deriveStage({ hasRawFile: true, job: job({ state: "running" }), bundleFiles: INSPECT_FILES });
    expect(statuses(stage)).toEqual(["done", "running", "todo", "todo", "todo"]);
    expect(stage.current).toEqual({ name: "Profile", status: "running" });
  });

  it("shows a running Inspect on Profile even after a full Apply", () => {
    const stage = deriveStage({ hasRawFile: true, job: job({ state: "running" }), bundleFiles: APPLY_FILES });
    expect(stage.current).toEqual({ name: "Profile", status: "running" });
    expect(statuses(stage).slice(2)).toEqual(["todo", "todo", "todo"]);
  });

  it("shows a running Apply on the first Apply step not yet done", () => {
    const stage = deriveStage({
      hasRawFile: false,
      job: job({ job: "apply" }),
      bundleFiles: [...INSPECT_FILES, "dataset.parquet", "masked.csv"],
    });
    expect(statuses(stage)).toEqual(["done", "done", "done", "running", "todo"]);
  });

  it("shows a running Apply on Mask when every Apply step is already done", () => {
    const stage = deriveStage({ hasRawFile: false, job: job({ job: "apply" }), bundleFiles: APPLY_FILES });
    expect(statuses(stage)).toEqual(["done", "done", "running", "todo", "todo"]);
  });

  // Fix round 2, item 1: the latest job's failure is not hidden behind an earlier run's bundle files.
  it.each(["failed", "cancelled"] as const)("shows a %s Inspect on Profile over an earlier Inspect's bundle", (state) => {
    const stage = deriveStage({ hasRawFile: true, job: job({ state }), bundleFiles: INSPECT_FILES });
    expect(statuses(stage)).toEqual(["done", state, "todo", "todo", "todo"]);
    expect(stage.current).toEqual({ name: "Profile", status: state });
  });

  it.each(["failed", "cancelled"] as const)("shows a %s Inspect on Profile over an earlier full Apply's bundle", (state) => {
    const stage = deriveStage({ hasRawFile: true, job: job({ state }), bundleFiles: APPLY_FILES });
    expect(statuses(stage)).toEqual(["done", state, "todo", "todo", "todo"]);
    expect(stage.current).toEqual({ name: "Profile", status: state });
  });

  it.each(["failed", "cancelled"] as const)("shows a %s Apply on Mask over an earlier full Apply's bundle", (state) => {
    const stage = deriveStage({ hasRawFile: false, job: job({ job: "apply", state }), bundleFiles: APPLY_FILES });
    expect(statuses(stage)).toEqual(["done", "done", state, "todo", "todo"]);
    expect(stage.current).toEqual({ name: "Mask", status: state });
  });

  it.each(["failed", "cancelled"] as const)("shows a %s Apply on Mask when Profile files are gone", (state) => {
    const stage = deriveStage({ hasRawFile: false, job: job({ job: "apply", state }), bundleFiles: [] });
    expect(statuses(stage)).toEqual(["done", "todo", state, "todo", "todo"]);
  });

  it("shows every Apply step done after a done Apply, whatever has gone from the bundle since (5b, fix round 2)", () => {
    const stage = deriveStage({ hasRawFile: false, job: job({ job: "apply", state: "done" }), bundleFiles: INSPECT_FILES });
    expect(stage.steps.map((s) => s.status)).toEqual(["done", "done", "done", "done", "done"]);
  });

  // Scenario 8 and the 2b contract: an expired run waits on nothing. Apply is not offered.
  it("shows an expired run after Inspect as Mask: expired, never ready for review", () => {
    const stage = deriveStage({
      hasRawFile: false,
      job: job({ state: "done", finished_at: "2026-10-31T08:53:00Z" }),
      bundleFiles: INSPECT_FILES,
      expired: true,
    });
    expect(statuses(stage)).toEqual(["done", "done", "expired", "todo", "todo"]);
    expect(stage.current).toEqual({ name: "Mask", status: "expired" });
  });

  it("fix round 3: shows Mask: expired while the raw file is still being deleted", () => {
    const stage = deriveStage({ hasRawFile: true, job: job({ state: "done", finished_at: "2026-10-31T08:53:00Z" }), bundleFiles: INSPECT_FILES, expired: true, uploaded: true });
    expect(stage.current).toEqual({ name: "Mask", status: "expired" });
  });

  it("shows a run swept before any job (T1) as Profile: expired", () => {
    const stage = deriveStage({ hasRawFile: false, job: null, bundleFiles: [], expired: true, uploaded: true });
    expect(statuses(stage)).toEqual(["done", "expired", "todo", "todo", "todo"]);
  });

  it("counts an upload whose raw file the engine has since removed (refused or swept)", () => {
    const stage = deriveStage({ hasRawFile: false, job: null, bundleFiles: [], uploaded: true });
    expect(statuses(stage)).toEqual(["done", "next", "todo", "todo", "todo"]);
  });
});


// Slice 3b-2, criterion 1 (D43): the run page links to the review when Mask reads "Ready for review".
import { reviewOffered } from "@/lib/stage";

describe("reviewOffered", () => {
  const done = job({ state: "done", finished_at: "2026-10-31T08:53:00Z" });
  it("is true after a finished Inspect, with the raw file still there", () => {
    expect(reviewOffered(deriveStage({ hasRawFile: true, job: done, bundleFiles: INSPECT_FILES }))).toBe(true);
  });

  it.each([
    ["Inspect is running", { hasRawFile: true, job: job({}), bundleFiles: [] }],
    ["the run expired", { hasRawFile: false, job: done, bundleFiles: INSPECT_FILES, expired: true }],
    ["Apply is running", { hasRawFile: true, job: job({ job: "apply" }), bundleFiles: INSPECT_FILES }],
    ["Apply is done", { hasRawFile: false, job: job({ job: "apply", state: "done" }), bundleFiles: APPLY_FILES }],
  ])("is false when %s", (_label, inputs) => {
    expect(reviewOffered(deriveStage(inputs))).toBe(false);
  });
});
