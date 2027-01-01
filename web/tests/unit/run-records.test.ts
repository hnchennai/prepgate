import { describe, expect, it } from "vitest";
import { parseExpired, parseJob, parseSheets } from "@/lib/run-records";

// The 2b records of a run folder, read with known keys only (2b contract).

const JOB = { schema: 1, job: "inspect", state: "running", error_code: null, started_at: "2026-12-11T10:00:00+00:00", finished_at: null, step: "ingest", rows: null, pid: 4242 };

describe("parseJob", () => {
  it("keeps step and rows, and drops the pid and any unknown key", () => {
    expect(parseJob({ ...JOB, rows: 2001, extra: "x" })).toEqual({ schema: 1, job: "inspect", state: "running", error_code: null, started_at: JOB.started_at, finished_at: null, step: "ingest", rows: 2001 });
  });

  it("reads a job.json from before 2b, with no step or rows, as null", () => {
    const old: Record<string, unknown> = { ...JOB };
    for (const key of ["step", "rows", "pid"]) delete old[key];
    expect(parseJob(old)).toMatchObject({ step: null, rows: null });
  });

  it.each([
    ["a step that is not a token", { step: "<b>x</b>" }],
    ["rows that are not a count", { rows: -1 }],
    ["rows as text", { rows: "2001" }],
    ["an error code that is not a token", { error_code: "Bad thing happened" }],
  ])("refuses %s", (_name, change) => {
    expect(parseJob({ ...JOB, ...change })).toBeNull();
  });
});

describe("parseExpired, parseSheets", () => {
  it("reads expired.json, and counts an unreadable one as expired and not confirmed", () => {
    expect(parseExpired({ schema: 1, expired_at: "2026-12-11T12:00:00+00:00", idle_limit_minutes: 120, raw_deleted: true })).toEqual({ expiredAt: "2026-12-11T12:00:00+00:00", idleLimitMinutes: 120, rawDeleted: true });
    expect(parseExpired(undefined)).toEqual({ expiredAt: null, idleLimitMinutes: null, rawDeleted: false });
    // Fix round 3: raw_deleted is three-valued. null: deletion in progress. Anything else not a
    // boolean, or a missing key, reads as not confirmed.
    const at = { schema: 1, expired_at: "2026-12-11T12:00:00+00:00", idle_limit_minutes: 120 };
    expect(parseExpired({ ...at, raw_deleted: null }).rawDeleted).toBeNull();
    expect(parseExpired({ ...at, raw_deleted: true }).rawDeleted).toBe(true);
    expect(parseExpired({ ...at, raw_deleted: false }).rawDeleted).toBe(false);
    expect(parseExpired({ ...at }).rawDeleted).toBe(false);
    expect(parseExpired({ ...at, raw_deleted: "yes" }).rawDeleted).toBe(false);
  });

  it("reads sheet names, and hides a name with a hidden character", () => {
    expect(parseSheets({ schema: 1, sheets: [{ index: 1, name: "Loans" }, { index: 2, name: "a‮b" }] })).toEqual([
      { index: 1, name: "Loans", hidden: false },
      { index: 2, name: "", hidden: false },
    ]);
    expect(parseSheets({ schema: 1, sheets: [{ index: 0, name: "x" }] })).toBeNull();
    expect(parseSheets({ schema: 1, sheets: [{ index: 1, name: "x".repeat(257) }] })).toBeNull();
  });
});
