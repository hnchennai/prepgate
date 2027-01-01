import { readdir, readFile, rm, writeFile } from "node:fs/promises";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { continueRun, uploadRun, type UploadDeps } from "@/lib/server/upload";
import { MAX_UPLOAD_BYTES } from "@/lib/upload-rules";
import { freePort, startFakeEngine, type FakeEngine } from "../helpers/fake-engine";
import { makeHome } from "../helpers/fixtures";

// Criterion 1 (D45, AC 1 to 3, T3): the server side of "Upload and inspect".

const RUN_ID = "9a8b7c6d5e4f30211203f4e5d6c7b8a9";
const FILE_NAME_WITH_A_NAME = "Ravi_Kumar_PAN_list.csv";
const SENTINEL = "SENTINELCELL0001";

let home: string;
let engine: FakeEngine;
let deps: UploadDeps;

beforeEach(async () => {
  home = await makeHome();
  engine = await startFakeEngine("0.1.0", 5_000, { home });
  deps = { home, env: { PREPGATE_ENGINE_URL: engine.url }, now: () => new Date("2026-12-11T09:30:15.123Z"), newRunId: () => RUN_ID };
});

afterEach(async () => {
  await engine.close();
  await rm(home, { recursive: true, force: true });
});

function form(overrides: Record<string, string | string[] | File | null> = {}): FormData {
  const fields: Record<string, string | string[] | File | null> = {
    file: new File([`loan_id,remark\nSYN0001,${SENTINEL}\n`], FILE_NAME_WITH_A_NAME, { type: "text/csv" }),
    dataset_name: "Synthetic retail book",
    source_system: "Synthetic LOS",
    owner: "Demo owner",
    as_of: "2026-10-31",
    use_cases: ["credit_model", "rag_llm"],
    outcome_column: "converted_flag",
    outcome_meaning: "converted",
    synthetic: "yes",
    ...overrides,
  };
  const data = new FormData();
  for (const [key, value] of Object.entries(fields)) {
    if (value === null) continue;
    for (const v of Array.isArray(value) ? value : [value]) data.append(key, v);
  }
  return data;
}

const runDir = () => path.join(home, "runs", RUN_ID);
const readJson = async (file: string) => JSON.parse(await readFile(path.join(runDir(), file), "utf8")) as Record<string, unknown>;
const runFolders = async () => readdir(path.join(home, "runs")).catch(() => [] as string[]);
const paths = () => engine.requests.map((r) => `${r.method} ${r.path.replace(RUN_ID, "<run>")}`);

describe("uploadRun stores the run, then asks the engine", () => {
  it("checks the engine first, writes run.json, inputs.json and raw/, then sheets, then Inspect", async () => {
    const result = await uploadRun(form(), deps);
    expect(result).toEqual({ kind: "stored", runId: RUN_ID });
    expect(paths()).toEqual(["GET /health", "POST /runs/<run>/sheets", "POST /runs/<run>/inspect"]);

    expect(await readJson("run.json")).toEqual({
      schema: 1,
      run_id: RUN_ID,
      created_at: "2026-12-11T09:30:15+00:00",
      dataset_name: "Synthetic retail book",
      source_system: "Synthetic LOS",
      owner: "Demo owner",
      as_of: "2026-10-31",
    });
    expect(await readJson("inputs.json")).toEqual({
      as_of_date: "2026-10-31",
      dataset_name: "Synthetic retail book",
      source_system: "Synthetic LOS",
      owner: "Demo owner",
      use_cases: ["credit_model", "rag_llm"],
      outcome_column: "converted_flag",
      outcome_meaning: "converted",
      synthetic: true,
    });
    expect(await readdir(path.join(runDir(), "raw"))).toEqual(["upload.csv"]);
    expect(await readFile(path.join(runDir(), "raw", "upload.csv"), "utf8")).toContain(SENTINEL);
    expect((await readJson("job.json")).state).toBe("running");
  });

  it("leaves the outcome keys out when no outcome is named", async () => {
    await uploadRun(form({ outcome_column: "", outcome_meaning: "" }), deps);
    const inputs = await readJson("inputs.json");
    expect(Object.keys(inputs)).not.toContain("outcome_column");
    expect(Object.keys(inputs)).not.toContain("outcome_meaning");
  });

  it("keeps a workbook's extension and nothing of the file's own name", async () => {
    await uploadRun(form({ file: new File(["PK\u0003\u0004"], "Ravi_Kumar.XLSX") }), deps);
    expect(await readdir(path.join(runDir(), "raw"))).toEqual(["upload.xlsx"]);
  });

  it("never writes the uploaded file's name or a cell value into a run record", async () => {
    await uploadRun(form(), deps);
    for (const record of ["run.json", "inputs.json"]) {
      const text = await readFile(path.join(runDir(), record), "utf8");
      expect(text).not.toContain("Ravi");
      expect(text).not.toContain(SENTINEL);
    }
  });

  it("sends the engine no body and no Origin (the engine refuses any other origin)", async () => {
    await uploadRun(form(), deps);
    for (const request of engine.requests) {
      expect(request.bodyBytes).toBe(0);
      expect(request.origin).toBeUndefined();
      expect(request.secFetchSite).toBeUndefined();
      expect(request.host).toBe(`127.0.0.1:${engine.port}`);
    }
  });
});

describe("a workbook with more than one sheet (D45, AC 2)", () => {
  it("stops after the sheets call: no Inspect until a sheet is picked", async () => {
    engine.setSheets({ sheets: ["Summary", "Loans", "Notes"] });
    expect(await uploadRun(form(), deps)).toEqual({ kind: "stored", runId: RUN_ID });
    expect(paths()).toEqual(["GET /health", "POST /runs/<run>/sheets"]);
    expect(await readdir(runDir())).not.toContain("job.json");
  });

  it("inspects a one-sheet workbook at once, with no sheet index", async () => {
    engine.setSheets({ sheets: ["Loans"] });
    await uploadRun(form(), deps);
    expect(paths()).toContain("POST /runs/<run>/inspect");
    expect(Object.keys(await readJson("inputs.json"))).not.toContain("sheet_index");
  });

  it("continueRun writes the picked sheet into inputs.json, then starts Inspect", async () => {
    engine.setSheets({ sheets: ["Summary", "Loans", "Notes"] });
    await uploadRun(form(), deps);
    expect(await continueRun(RUN_ID, 2, deps)).toEqual({ kind: "started" });
    expect((await readJson("inputs.json")).sheet_index).toBe(2);
    expect((await readJson("inputs.json")).dataset_name).toBe("Synthetic retail book");
    expect(paths().at(-1)).toBe("POST /runs/<run>/inspect");
  });

  it("continueRun refuses a sheet the workbook does not have, and changes nothing", async () => {
    engine.setSheets({ sheets: ["Summary", "Loans"] });
    await uploadRun(form(), deps);
    const before = await readFile(path.join(runDir(), "inputs.json"), "utf8");
    const calls = engine.requests.length;
    expect(await continueRun(RUN_ID, 3, deps)).toEqual({ kind: "not_ready" });
    expect(await readFile(path.join(runDir(), "inputs.json"), "utf8")).toBe(before);
    expect(engine.requests.length).toBe(calls);
  });

  it("continueRun with no sheet still asks which sheet", async () => {
    engine.setSheets({ sheets: ["Summary", "Loans"] });
    await uploadRun(form(), deps);
    expect(await continueRun(RUN_ID, null, deps)).toEqual({ kind: "needs_sheet" });
  });
});

describe("refusals before anything is written (T3, scenario 9)", () => {
  it("refuses when the engine is down, says how to start it, and stores nothing", async () => {
    const down = { ...deps, env: { PREPGATE_ENGINE_URL: `http://127.0.0.1:${await freePort()}` } };
    const result = await uploadRun(form(), down);
    expect(result).toEqual({
      kind: "refused",
      reason: "engine_down",
      message: "The engine is not running, so nothing was stored. Start it, then upload again.",
    });
    expect(await runFolders()).toEqual([]);
  });

  it("refuses a file over 50 MB on the server too, before the engine is asked", async () => {
    const big = new File([new Uint8Array(MAX_UPLOAD_BYTES + 1)], "big.csv");
    const result = await uploadRun(form({ file: big }), deps);
    expect(result).toEqual({ kind: "refused", reason: "file", message: "This file is 50.1 MB. The limit is 50 MB. Nothing was stored." });
    expect(engine.requests).toEqual([]);
    expect(await runFolders()).toEqual([]);
  });

  it("refuses a missing or empty file", async () => {
    expect(await uploadRun(form({ file: null }), deps)).toMatchObject({ kind: "invalid", errors: { file: "Choose a CSV or XLSX file." } });
    expect(await uploadRun(form({ file: new File([], "e.csv") }), deps)).toMatchObject({
      kind: "invalid",
      errors: { file: "This file is empty. Nothing was stored." },
    });
    expect(await runFolders()).toEqual([]);
  });

  it("refuses bad run details field by field, with no engine call", async () => {
    const result = await uploadRun(form({ dataset_name: "", use_cases: [] }), deps);
    expect(result).toEqual({
      kind: "invalid",
      errors: { datasetName: "Give the dataset a name.", useCases: "Pick at least one use case." },
    });
    expect(engine.requests).toEqual([]);
    expect(await runFolders()).toEqual([]);
  });

  it("removes a half-written run when a write fails, and says nothing was stored", async () => {
    await writeFile(path.join(home, "runs"), "a file where the runs folder should be");
    const result = await uploadRun(form(), deps);
    expect(result).toEqual({ kind: "refused", reason: "store_failed", message: "The file could not be stored. Nothing was stored. Check the disk has room, then upload again." });
  });
});

describe("engine answers after the file is stored", () => {
  it("a file the engine refuses: the run is kept, failed by the engine, and Inspect is not asked", async () => {
    engine.setSheets({ refuse: "WORKBOOK_ENCRYPTED" });
    expect(await uploadRun(form(), deps)).toEqual({ kind: "stored", runId: RUN_ID });
    expect(paths()).toEqual(["GET /health", "POST /runs/<run>/sheets"]);
    expect(await readJson("job.json")).toMatchObject({ state: "failed", error_code: "WORKBOOK_ENCRYPTED" });
  });

  it("a sheets call that fails leaves the run without a job, to start again from the run page", async () => {
    engine.setSheets({ status: 500 });
    expect(await uploadRun(form(), deps)).toEqual({ kind: "stored", runId: RUN_ID, problem: "HTTP_INTERNAL_ERROR" });
    expect(await readdir(runDir())).not.toContain("job.json");
    expect(await continueRun(RUN_ID, null, deps)).toEqual({ kind: "engine_error", code: "HTTP_INTERNAL_ERROR" });
  });

  it("an Inspect the engine refuses comes back by its code", async () => {
    engine.setInspect({ status: 409, code: "HTTP_CONFLICT" });
    expect(await uploadRun(form(), deps)).toEqual({ kind: "stored", runId: RUN_ID, problem: "HTTP_CONFLICT" });
    expect(await continueRun(RUN_ID, null, deps)).toEqual({ kind: "engine_error", code: "HTTP_CONFLICT" });
  });

  it("an engine code that is not a plain token is not passed on", async () => {
    engine.setInspect({ status: 500, code: "<b>not a code</b>" });
    await uploadRun(form(), deps);
    expect(await continueRun(RUN_ID, null, deps)).toEqual({ kind: "engine_error", code: "UNEXPECTED_ERROR" });
  });

  it("continueRun does nothing for a run that already has a job", async () => {
    await uploadRun(form(), deps);
    const calls = engine.requests.length;
    expect(await continueRun(RUN_ID, null, deps)).toEqual({ kind: "started" });
    expect(engine.requests.length).toBe(calls);
  });

  it("continueRun refuses an unknown or invalid run id without a call", async () => {
    expect(await continueRun("ffffffffffffffffffffffffffffffff", null, deps)).toEqual({ kind: "not_ready" });
    expect(await continueRun("../../etc", null, deps)).toEqual({ kind: "not_ready" });
    expect(engine.requests).toEqual([]);
  });
});

// ---------------------------------------------------------------- fix round 1

describe("D51 and D53: synthetic, purpose and retention go into inputs.json", () => {
  it("writes synthetic true when the box is ticked, and purpose and retention as typed", async () => {
    await uploadRun(form({ purpose: "  Train a synthetic default model ", retention: "Seven years" }), deps);
    const inputs = await readJson("inputs.json");
    expect(inputs.synthetic).toBe(true);
    expect(inputs.purpose).toBe("Train a synthetic default model");
    expect(inputs.retention).toBe("Seven years");
  });

  it("writes synthetic false when the box is not ticked, and leaves blank purpose and retention out", async () => {
    await uploadRun(form({ synthetic: null, purpose: "   ", retention: "" }), deps);
    const inputs = await readJson("inputs.json");
    expect(inputs.synthetic).toBe(false);
    expect(Object.keys(inputs)).not.toContain("purpose");
    expect(Object.keys(inputs)).not.toContain("retention");
  });

  it("holds purpose and retention to the engine's text rules", async () => {
    const long = "x".repeat(121);
    expect(await uploadRun(form({ purpose: long, retention: "Kept​forever" }), deps)).toEqual({
      kind: "invalid",
      errors: { purpose: "Use 120 characters or fewer.", retention: "Remove the hidden or control characters." },
    });
    expect(await runFolders()).toEqual([]);
  });
});

describe("S1: the sheet is written once, and never after Inspect started", () => {
  it("two tabs picking different sheets at once: one starts Inspect, the other is refused", async () => {
    engine.setSheets({ sheets: ["Summary", "Loans", "Notes"] });
    await uploadRun(form(), deps);
    const results = await Promise.all([continueRun(RUN_ID, 2, deps), continueRun(RUN_ID, 3, deps)]);
    expect(results).toEqual([{ kind: "started" }, { kind: "not_ready" }]);
    expect((await readJson("inputs.json")).sheet_index).toBe(2);
    expect(paths().filter((p) => p.endsWith("/inspect"))).toHaveLength(1);
  });

  it("a different sheet after one was written is refused, and the file keeps the first", async () => {
    engine.setSheets({ sheets: ["Summary", "Loans"] });
    engine.setInspect({ status: 500, code: "UNEXPECTED_ERROR" });
    await uploadRun(form(), deps);
    expect(await continueRun(RUN_ID, 2, deps)).toEqual({ kind: "engine_error", code: "UNEXPECTED_ERROR" });
    engine.setInspect("start");
    expect(await continueRun(RUN_ID, 1, deps)).toEqual({ kind: "not_ready" });
    expect((await readJson("inputs.json")).sheet_index).toBe(2);
    // The same sheet again goes on: a retry after a failed call is not stuck.
    expect(await continueRun(RUN_ID, 2, deps)).toEqual({ kind: "started" });
  });

  it("refuses to write the sheet when job.json appears before the write", async () => {
    engine.setSheets({ sheets: ["Summary", "Loans"] });
    await uploadRun(form(), deps);
    const { setSheetIndex } = await import("@/lib/server/run-writer");
    await writeFile(path.join(runDir(), "job.json"), JSON.stringify({ schema: 1, job: "inspect", state: "running" }));
    expect(await setSheetIndex(home, RUN_ID, 2)).toBe(false);
    expect(Object.keys(await readJson("inputs.json"))).not.toContain("sheet_index");
  });
});

describe("S2: a timeout is not a stopped engine", () => {
  it("an engine that does not answer in time: the outcome is unknown", async () => {
    engine.setInspect("hang");
    const quick = { ...deps, postTimeoutMs: 300 };
    expect(await uploadRun(form(), quick)).toEqual({ kind: "stored", runId: RUN_ID, problem: "WEB_NO_ANSWER" });
  });

  it("an engine that refuses the connection: not running, nothing changed", async () => {
    await uploadRun(form({}), deps);
    const down = { ...deps, env: { PREPGATE_ENGINE_URL: `http://127.0.0.1:${await freePort()}` } };
    await rm(path.join(runDir(), "job.json"));
    expect(await continueRun(RUN_ID, null, down)).toEqual({ kind: "engine_down" });
  });
});

describe("S6: why Inspect did not start goes with the run page", () => {
  it("carries the engine's code when the sheets call fails", async () => {
    engine.setSheets({ status: 500 });
    expect(await uploadRun(form(), deps)).toEqual({ kind: "stored", runId: RUN_ID, problem: "HTTP_INTERNAL_ERROR" });
  });

  it("carries the engine's code when Inspect is refused", async () => {
    engine.setInspect({ status: 409, code: "HTTP_CONFLICT" });
    expect(await uploadRun(form(), deps)).toEqual({ kind: "stored", runId: RUN_ID, problem: "HTTP_CONFLICT" });
  });

  it("carries nothing when Inspect started, or when the page shows why from the records", async () => {
    expect(await uploadRun(form(), deps)).toEqual({ kind: "stored", runId: RUN_ID });
  });
});

describe("N4: the fake engine follows the ADR", () => {
  it("cancel is 409 when no job is running", async () => {
    await uploadRun(form(), deps);
    await writeFile(path.join(runDir(), "job.json"), JSON.stringify({ schema: 1, job: "inspect", state: "done" }));
    const response = await fetch(`${engine.url}/runs/${RUN_ID}/cancel`, { method: "POST" });
    expect(response.status).toBe(409);
  });

  it("Inspect of a workbook with more than one sheet and no sheet_index fails with SHEET_CHOICE_REQUIRED", async () => {
    engine.setSheets({ sheets: ["Summary", "Loans"] });
    await uploadRun(form(), deps);
    const response = await fetch(`${engine.url}/runs/${RUN_ID}/inspect`, { method: "POST" });
    expect(response.status).toBe(202);
    expect(await readJson("job.json")).toMatchObject({ state: "failed", error_code: "SHEET_CHOICE_REQUIRED" });
  });
});

describe("engine review: /sheets answers 500 for its own failure and leaves the run untouched", () => {
  it("the run keeps its file and no job, and a second press lists the sheets again", async () => {
    engine.setSheets({ status: 500 });
    expect(await uploadRun(form(), deps)).toEqual({ kind: "stored", runId: RUN_ID, problem: "HTTP_INTERNAL_ERROR" });
    expect(await readdir(runDir())).not.toContain("job.json");
    expect(await readdir(runDir())).not.toContain("sheets.json");
    expect(await readdir(path.join(runDir(), "raw"))).toEqual(["upload.csv"]);
    engine.setSheets({ sheets: ["Loans"] });
    expect(await continueRun(RUN_ID, null, deps)).toEqual({ kind: "started" });
    expect(paths().filter((p) => p.endsWith("/sheets"))).toHaveLength(2);
  });

  it("the fake engine writes hidden into sheets.json", async () => {
    engine.setSheets({ sheets: ["Summary", "Loans"], hidden: [1] });
    await uploadRun(form(), deps);
    const listed = (await readJson("sheets.json")).sheets as { index: number; name: string; hidden: boolean }[];
    expect(listed.map((s) => s.hidden)).toEqual([true, false]);
  });
});

describe("fix round 2: the sheets call waits 35 s, as the engine gives its child 30 s", () => {
  it("asks /sheets with a 35 s timeout and /inspect with the usual 10 s", async () => {
    const { SHEETS_TIMEOUT_MS } = await import("@/lib/server/engine");
    expect(SHEETS_TIMEOUT_MS).toBe(35_000);
    const spy = vi.spyOn(AbortSignal, "timeout");
    try {
      await uploadRun(form(), deps);
      expect(spy.mock.calls.map((c) => c[0])).toEqual([1500, 35_000, 10_000]);
    } finally {
      spy.mockRestore();
    }
  });
});
