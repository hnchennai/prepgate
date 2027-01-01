import { mkdir, rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { listRuns, mapWithLimit, readRun, resolveHome } from "@/lib/server/run-store";
import {
  makeHome,
  makeMixedHome,
  RUN_A,
  RUN_B,
  RUN_BAD_JSON,
  RUN_BLANK,
  RUN_C,
  RUN_NO_RECORD,
  runRecord,
  writeRun,
} from "../helpers/fixtures";

let home: string;
const savedHome = process.env.PREPGATE_HOME;

afterEach(async () => {
  process.env.PREPGATE_HOME = savedHome;
  if (home) await rm(home, { recursive: true, force: true });
});

describe("resolveHome", () => {
  it("uses PREPGATE_HOME when set", () => {
    expect(resolveHome({ PREPGATE_HOME: "/tmp/somewhere" }, "/repo/web")).toBe("/tmp/somewhere");
  });

  it("defaults to .local/prepgate in the repo, beside web/", () => {
    expect(resolveHome({}, "/repo/web")).toBe(path.join("/repo", ".local", "prepgate"));
  });

  it("treats an empty value as not set", () => {
    expect(resolveHome({ PREPGATE_HOME: "" }, "/repo/web")).toBe(path.join("/repo", ".local", "prepgate"));
  });

  it("resolves a relative value against the web folder", () => {
    expect(resolveHome({ PREPGATE_HOME: "../store" }, "/repo/web")).toBe(path.join("/repo", "store"));
  });
});

describe("listRuns", () => {
  it("returns nothing for a home with no runs folder", async () => {
    home = await makeHome();
    expect(await listRuns(home)).toEqual({ runs: [], unreadable: 0 });
  });

  it("returns nothing for an empty runs folder", async () => {
    home = await makeHome();
    await mkdir(path.join(home, "runs"));
    expect(await listRuns(home)).toEqual({ runs: [], unreadable: 0 });
  });

  it("lists good runs newest first and counts the records it could not read", async () => {
    home = await makeMixedHome();
    const { runs, unreadable } = await listRuns(home);
    expect(runs.map((r) => r.runId)).toEqual([RUN_B, RUN_C, RUN_A, RUN_BLANK]);
    expect(runs.map((r) => r.datasetName)).toEqual([
      "Newest synthetic book",
      "Middle synthetic book",
      "Oldest synthetic book",
      "Blank fields synthetic book",
    ]);
    // Bad JSON, wrong schema, run id mismatch. A folder with no run.json is not counted:
    // in 2b a run still being created would otherwise flash the note.
    expect(unreadable).toBe(3);
  });

  it("gives each run its stage", async () => {
    home = await makeMixedHome();
    const { runs } = await listRuns(home);
    const byId = Object.fromEntries(runs.map((r) => [r.runId, r.stage.current]));
    expect(byId[RUN_A]).toEqual({ name: "Upload", status: "next" });
    expect(byId[RUN_B]).toEqual({ name: "Profile", status: "running" });
    expect(byId[RUN_C]).toEqual({ name: "Profile", status: "next" });
    expect(byId[RUN_BLANK]).toEqual({ name: "Mask", status: "review" });
  });

  it.each([
    ["a missing dataset name", { dataset_name: undefined }],
    ["an empty dataset name", { dataset_name: "  " }],
    ["a created time that is not a date", { created_at: "soon" }],
    ["a created time with no zone", { created_at: "2026-10-31T08:52:00" }],
    ["an as-of date in the wrong shape", { as_of: "31/10/2026" }],
    ["a dataset name that is not text", { dataset_name: 42 }],
  ])("counts a record with %s as unreadable", async (_label, overrides) => {
    home = await makeHome();
    await writeRun(home, RUN_A, runRecord(RUN_A, overrides));
    expect(await listRuns(home)).toEqual({ runs: [], unreadable: 1 });
  });

  it("counts a run.json that is an array or null as unreadable", async () => {
    home = await makeHome();
    await writeRun(home, RUN_A, "[]");
    await writeRun(home, RUN_B, "null");
    expect(await listRuns(home)).toEqual({ runs: [], unreadable: 2 });
  });

  it("counts an oversized run.json as unreadable without parsing it", async () => {
    home = await makeHome();
    const big = JSON.stringify(runRecord(RUN_A, { padding: "x".repeat(200_000) }));
    await writeRun(home, RUN_A, big);
    expect(await listRuns(home)).toEqual({ runs: [], unreadable: 1 });
  });

  it("counts a run.json that is a folder as unreadable", async () => {
    home = await makeHome();
    await mkdir(path.join(home, "runs", RUN_A, "run.json"), { recursive: true });
    expect(await listRuns(home)).toEqual({ runs: [], unreadable: 1 });
  });

  it("a malformed job.json is a state of its own: what the run does is not known (5b fix round 1, item 3)", async () => {
    home = await makeHome();
    const dir = await writeRun(home, RUN_A, runRecord(RUN_A), { raw: true });
    await writeFile(path.join(dir, "job.json"), "{oops");
    const { runs } = await listRuns(home);
    expect(runs[0]?.stage.current).toEqual({ name: "Profile", status: "unknown" });
  });
});

describe("readRun", () => {
  beforeEach(async () => {
    home = await makeMixedHome();
  });

  it("reads one run with its metadata and stage", async () => {
    const result = await readRun(home, RUN_B);
    expect(result.kind).toBe("found");
    const run = result.kind === "found" ? result.run : null;
    expect(run).toMatchObject({
      runId: RUN_B,
      datasetName: "Newest synthetic book",
      createdAt: "2026-11-02T10:15:00Z",
      sourceSystem: "Synthetic LOS",
      owner: "Demo owner",
      asOf: "2026-10-31",
    });
    expect(run?.stage.current).toEqual({ name: "Profile", status: "running" });
  });

  it("says missing for an unknown run id", async () => {
    expect(await readRun(home, "ffffffffffffffffffffffffffffffff")).toEqual({ kind: "missing" });
  });

  it("says unreadable for a record that cannot be read", async () => {
    expect(await readRun(home, RUN_BAD_JSON)).toEqual({ kind: "unreadable", jobMayRun: false });
  });

  it("says missing for a run folder with no run.json yet", async () => {
    expect(await readRun(home, RUN_NO_RECORD)).toEqual({ kind: "missing" });
  });

  it("refuses an invalid run id before building a path", async () => {
    // A folder that a path join would find, if the id were not checked first.
    await mkdir(path.join(home, "escape"), { recursive: true });
    await writeFile(path.join(home, "escape", "run.json"), JSON.stringify(runRecord("../escape")));
    expect(await readRun(home, "../escape")).toEqual({ kind: "missing" });
    expect(await readRun(home, "not-a-run")).toEqual({ kind: "missing" });
    expect(await readRun(home, RUN_A.slice(1))).toEqual({ kind: "missing" });
  });
});

describe("reading many runs", () => {
  it("lists 40 runs", async () => {
    home = await makeHome();
    const ids = Array.from({ length: 40 }, (_, i) => i.toString(16).padStart(32, "a"));
    await Promise.all(ids.map((id) => writeRun(home, id, runRecord(id))));
    const { runs, unreadable } = await listRuns(home);
    expect(runs).toHaveLength(40);
    expect(unreadable).toBe(0);
  });
});

describe("mapWithLimit", () => {
  it("never has more than the limit in flight, and keeps the order", async () => {
    let inFlight = 0;
    let most = 0;
    const result = await mapWithLimit(Array.from({ length: 50 }, (_, i) => i), 16, async (n) => {
      inFlight++;
      most = Math.max(most, inFlight);
      await new Promise((r) => setTimeout(r, 1 + (n % 3)));
      inFlight--;
      return n * 2;
    });
    expect(most).toBe(16);
    expect(result).toEqual(Array.from({ length: 50 }, (_, i) => i * 2));
  });

  it("handles fewer items than the limit, and none", async () => {
    expect(await mapWithLimit([1, 2], 16, async (n) => n + 1)).toEqual([2, 3]);
    expect(await mapWithLimit([], 16, async (n: number) => n)).toEqual([]);
  });
});
