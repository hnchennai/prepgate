import { rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { renderToStaticMarkup } from "react-dom/server";
import { createElement } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RawFilePanel } from "@/app/runs/[runId]/raw-file-panel";
import { rawFileView, type RawRecord } from "@/lib/raw-record";
import { parseExpired, parseJob } from "@/lib/run-records";
import { expiredSentence } from "@/lib/run-view";
import { readRecord } from "@/lib/server/run-store";
import { deriveStage, reviewOffered, type Job } from "@/lib/stage";
import { makeHome } from "../helpers/fixtures";

// Slice 5b, fix round 2, the web's items that need no page.

const opens = vi.hoisted(() => ({ failing: 0, count: 0 }));
vi.mock("node:fs/promises", async (original) => {
  const real = await original<typeof import("node:fs/promises")>();
  return {
    ...real,
    open: (...args: Parameters<typeof real.open>) => {
      opens.count++;
      if (opens.failing-- > 0) return Promise.reject(Object.assign(new Error(), { code: "EIO" }));
      return real.open(...args);
    },
  };
});

const job = (state: string, finished: string | null, kind = "inspect") =>
  parseJob({ schema: 1, job: kind, state, error_code: null, started_at: "2026-12-26T07:00:00+00:00", finished_at: finished, step: null, rows: 4 }) as Job;
const expired = (at: string | null, minutes: unknown = 120) => parseExpired({ schema: 1, expired_at: at, idle_limit_minutes: minutes, raw_deleted: true });
const NO_APPLY = "Apply is not offered. To mask this file, start a new run with it.";
const FINISHED = "2026-12-26T08:00:00+00:00";

describe("item 3: why a run expired, from its recorded times", () => {
  it.each([
    [120, "2-hour"],
    [60, "1-hour"],
    [90, "90-minute"],
    [1, "1-minute"],
    [1440, "24-hour"],
    ["x", "time"],
    [0, "time"],
  ])("a limit of %s that passed is named", (minutes, words) => {
    expect(expiredSentence(expired("2026-12-27T09:00:00+00:00", minutes), job("done", FINISHED))).toBe(`This run passed its ${words} limit before Apply was started. ${NO_APPLY}`);
  });
  it.each([
    ["at once", "2026-12-26T08:00:40+00:00", false],
    ["a second before the limit", "2026-12-26T09:59:59+00:00", false],
    ["at the limit, to the second", "2026-12-26T10:00:00+00:00", true],
    ["in another time zone, before", "2026-12-26T14:00:00+05:30", false],
  ])("a done Inspect that expired %s", (_, at, passed) => {
    const words = passed ? "This run passed its 2-hour limit before Apply was started." : "The uploaded file was no longer there to mask.";
    expect(expiredSentence(expired(at), job("done", FINISHED))).toBe(`${words} ${NO_APPLY}`);
  });
  it("only a done Inspect can expire before its limit", () => {
    // The engine times every other run from its upload, and expires it past the limit only.
    for (const one of [null, job("failed", FINISHED)]) expect(expiredSentence(expired("2026-12-26T08:00:40+00:00"), one)).toContain("passed its 2-hour limit");
  });
  it("with no record of it at hand, only that it has expired is said", () => {
    expect(expiredSentence(null, null)).toBe(`This run has expired. ${NO_APPLY}`);
  });
  it("the raw file panel gives the same reason, and not beside the expired section", () => {
    const record: RawRecord = { kind: "deleted", sha256: "a".repeat(64), sizeBytes: 7, deletedAt: FINISHED, when: "idle_limit" };
    const state = { job: job("done", FINISHED), expired: null, hasRawFile: false, uploaded: true };
    expect(rawFileView(state, record)).toMatchObject({ why: "This run passed its time limit before Apply was started." });
    expect(rawFileView({ ...state, expired: expired("2026-12-27T09:00:00+00:00") }, record)).toMatchObject({ why: null });
  });
});

describe("item 6: a small record is tried once more, and once only", () => {
  let home: string;
  beforeEach(async () => {
    home = await makeHome();
    await writeFile(path.join(home, "a.json"), '{"a": 1}');
    opens.count = 0;
  });
  afterEach(() => rm(home, { recursive: true, force: true }));
  it.each([
    [1, { kind: "ok", value: { a: 1 } }],
    [2, { kind: "unreadable" }],
  ])("%s failed reads", async (failing, result) => {
    opens.failing = failing;
    expect(await readRecord(path.join(home, "a.json"))).toEqual(result);
    expect(opens.count).toBe(2);
  });
  it("a record that is not there is asked for once", async () => {
    opens.failing = 0;
    expect(await readRecord(path.join(home, "none.json"))).toEqual({ kind: "missing" });
    expect(opens.count).toBe(1);
  });
});

describe("item 7: a done Apply is never a review", () => {
  const files = ["profile.json", "columns.json", "findings.json", "dataset.parquet", "masked.csv", "scores.json", "evidence_pack.pdf"];
  it.each(["masked.csv", "dataset.parquet", "scores.json", "evidence_pack.pdf"])("%s missing", (gone) => {
    const stage = deriveStage({ hasRawFile: false, uploaded: true, job: job("done", FINISHED, "apply"), bundleFiles: files.filter((f) => f !== gone) });
    expect(stage.steps.map((s) => s.status)).toEqual(["done", "done", "done", "done", "done"]);
    expect(reviewOffered(stage)).toBe(false);
  });
});

it("item 10: a raw folder that cannot be read says what to do", () => {
  expect(renderToStaticMarkup(createElement(RawFilePanel, { view: { kind: "unknown" } }))).toContain(
    "whether the file is still there is not known. Check that PrepGate can open the run folder, then reload the page.",
  );
});
