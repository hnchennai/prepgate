import { access, mkdir, rm, symlink, writeFile } from "node:fs/promises";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { deletedLine } from "@/lib/deleted-run";
import { deleteRun, readDeletedRun } from "@/lib/server/run-delete";
import { bannedWordsIn } from "../helpers/banned";
import { deleteRecord, freePort, startFakeEngine, type FakeEngine } from "../helpers/fake-engine";
import { makeHome, RUN_A, RUN_B, runRecord, writeRun } from "../helpers/fixtures";

// Slice 5b, part C, the web half: asking the engine to delete a run, and what the runs list says.

let home: string;
let engine: FakeEngine;
beforeEach(async () => {
  home = await makeHome();
  engine = await startFakeEngine("0.1.0", 5_000, { home });
  await writeRun(home, RUN_A, runRecord(RUN_A), { raw: true });
});
afterEach(async () => {
  await engine.close();
  await rm(home, { recursive: true, force: true });
});
const deps = (url = engine.url) => ({ home, env: { PREPGATE_ENGINE_URL: url }, postTimeoutMs: 200 });
const running = { schema: 1, job: "inspect", state: "running", error_code: null, started_at: "2026-12-26T09:00:00+00:00", finished_at: null };
const there = () => access(path.join(home, "runs", RUN_A, "raw", "synthetic_tape.csv")).then(() => true, () => false);

describe("criterion 14: asking the engine", () => {
  it("sends one DELETE with no body, and the web deletes nothing itself", async () => {
    expect(await deleteRun(RUN_A, deps())).toEqual({ kind: "deleted" });
    expect(engine.requests).toEqual([expect.objectContaining({ method: "DELETE", path: `/runs/${RUN_A}`, bodyBytes: 0, origin: undefined })]);
    expect(await there()).toBe(false);
  });

  it("an id that is no run id never reaches the engine", async () => {
    for (const id of ["", "../runs", RUN_A.toUpperCase()]) expect(await deleteRun(id, deps())).toEqual({ kind: "not_found" });
    expect(engine.requests).toEqual([]);
  });

  it("engine down, no answer in time, a dropped connection: each is its own, and claims nothing of the run", async () => {
    expect(await deleteRun(RUN_A, deps(`http://127.0.0.1:${await freePort()}`))).toEqual({ kind: "engine_down" });
    engine.setDelete("hang");
    expect(await deleteRun(RUN_A, deps())).toEqual({ kind: "no_answer" });
    engine.setDelete("drop");
    // The engine may have begun: it is not the same as an engine that was never reached.
    expect(await deleteRun(RUN_A, deps())).toEqual({ kind: "no_answer" });
  });

  it("409: says a job runs when one does, else that the engine is working on the run", async () => {
    engine.setDelete({ status: 409, code: "HTTP_CONFLICT" });
    expect(await deleteRun(RUN_A, deps())).toEqual({ kind: "busy" });
    await writeFile(path.join(home, "runs", RUN_A, "job.json"), JSON.stringify(running));
    expect(await deleteRun(RUN_A, deps())).toEqual({ kind: "job_running" });
    expect(await there()).toBe(true);
  });

  it("not finished, unknown to the engine, any other failure", async () => {
    engine.setDelete({ status: 500, code: "HTTP_INTERNAL_ERROR" });
    expect(await deleteRun(RUN_A, deps())).toEqual({ kind: "engine_error", code: "HTTP_INTERNAL_ERROR" });
    engine.setDelete("unfinished");
    expect(await deleteRun(RUN_A, deps())).toEqual({ kind: "unfinished" });
    expect(await deleteRun(RUN_B, deps())).toEqual({ kind: "not_found" });
  });

  it("a 200 that is not this run's finished record is not taken for a delete", async () => {
    engine.setDelete({ status: 200, code: "WHATEVER" });
    expect(await deleteRun(RUN_A, deps())).toEqual({ kind: "engine_error", code: "WHATEVER" });
  });
});

describe("criterion 15: the line on the runs list, from the record only", () => {
  const write = async (record: unknown, id = RUN_B) => {
    await mkdir(path.join(home, "deleted-runs"), { recursive: true });
    await writeFile(path.join(home, "deleted-runs", `${id}.json`), typeof record === "string" ? record : JSON.stringify(record));
  };
  const read = () => readDeletedRun(home, RUN_B);

  it("deleted: only when the record says so and no run folder is there", async () => {
    expect(await read()).toBeNull();
    await write(deleteRecord(RUN_B));
    expect(await read()).toEqual({ state: "deleted", rawUnconfirmed: false });
    await writeRun(home, RUN_B, runRecord(RUN_B));
    expect(await read()).toBeNull();
  });

  it("not finished is said as such, whether or not the folder was moved out", async () => {
    await write(deleteRecord(RUN_B, false));
    expect(await read()).toEqual({ state: "not_finished", filesLeft: false });
    await writeRun(home, RUN_B, runRecord(RUN_B));
    expect(await read()).toEqual({ state: "not_finished", filesLeft: true });
  });

  it("carries that the raw file was not confirmed deleted", async () => {
    await write(deleteRecord(RUN_B, true, { raw_file: { sha256: null, size_bytes: null, deleted_at: null, verified_absent: false } }));
    expect(await read()).toEqual({ state: "deleted", rawUnconfirmed: true });
  });

  it.each([
    ["not JSON", "{"],
    ["another run's record", deleteRecord(RUN_A)],
    ["another schema", deleteRecord(RUN_B, true, { schema: 2 })],
    ["a word outside the list", deleteRecord(RUN_B, true, { state: "gone" })],
    ["deleted, not checked", deleteRecord(RUN_B, true, { verified_absent: false })],
    ["too large", deleteRecord(RUN_B, true, { padding: "x".repeat(5_000) })],
  ])("a record off its shape says nothing: %s", async (_, record) => {
    await write(record);
    expect(await read()).toBeNull();
  });

  it("a link in place of the record, or an id that is no id, says nothing", async () => {
    await mkdir(path.join(home, "deleted-runs"), { recursive: true });
    await writeFile(path.join(home, "elsewhere.json"), JSON.stringify(deleteRecord(RUN_B)));
    await symlink(path.join(home, "elsewhere.json"), path.join(home, "deleted-runs", `${RUN_B}.json`));
    expect(await read()).toBeNull();
    for (const id of ["../elsewhere", "", undefined, [RUN_B]]) expect(await readDeletedRun(home, id as string)).toBeNull();
  });

  it("the words: the short run id, no banned word, no em dash", () => {
    const lines = [
      deletedLine(RUN_B, { state: "deleted", rawUnconfirmed: false }),
      deletedLine(RUN_B, { state: "deleted", rawUnconfirmed: true }),
      deletedLine(RUN_B, { state: "not_finished", filesLeft: true }),
      deletedLine(RUN_B, { state: "not_finished", filesLeft: false }),
    ];
    expect(lines).toEqual([
      "Run 1b2c3d4e was deleted.",
      "Run 1b2c3d4e was deleted, but the engine could not confirm that its uploaded file is gone. Another name for that file may be on this disk.",
      "Run 1b2c3d4e is not fully deleted. Some of its files are still on this computer. The engine tries again each minute while it is running.",
      "The delete of run 1b2c3d4e is not finished. The engine tries again each minute while it is running.",
    ]);
    for (const line of lines) {
      expect(bannedWordsIn(line)).toEqual([]);
      expect(line).not.toContain("\u2014");
    }
  });
});
