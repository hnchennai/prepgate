import { closeSync, openSync, readFileSync, writeSync } from "node:fs";
import { chmod, mkdir, rename, rm, symlink, writeFile } from "node:fs/promises";
import { execFileSync } from "node:child_process";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { deletedLine } from "@/lib/deleted-run";
import { rawFileView } from "@/lib/raw-record";
import { parseExpired } from "@/lib/run-records";
import { expiredSentence, expiredWords, runPanel } from "@/lib/run-view";
import { openDownload } from "@/lib/server/downloads";
import { readRawRecord } from "@/lib/server/raw-record";
import { deleteRun, readDeletedRun, readUnfinishedDeletes } from "@/lib/server/run-delete";
import { listRuns, readRunState, readScores, readSmallJson } from "@/lib/server/run-store";
import { bannedWordsIn } from "../helpers/banned";
import { writeExports } from "../helpers/downloads";
import { deleteRecord, startFakeEngine } from "../helpers/fake-engine";
import { makeHome, RUN_A, RUN_B, runRecord, writeRun } from "../helpers/fixtures";
import { WEB } from "../helpers/source";

// Slice 5b, fix round 1, the server's half of the web items.

let home: string;
beforeEach(async () => {
  home = await makeHome();
});
afterEach(() => rm(home, { recursive: true, force: true }));

const job = (state: string, extra: Record<string, unknown> = {}) => ({ schema: 1, job: "apply", state, error_code: null, started_at: "2026-12-26T09:00:00+00:00", finished_at: null, step: null, rows: null, pid: null, ...extra });
const stateOf = async (id = RUN_A) => {
  const lookup = await readRunState(home, id);
  if (lookup.kind !== "found") throw new Error(lookup.kind);
  return lookup.state;
};

describe("item 3: a record replaced while it is read", () => {
  it("is read whole every time, the old one or the new one, however often it is replaced", async () => {
    const file = path.join(home, "job.json");
    // As the engine writes it: a new file moved over the old one, longer or shorter each time.
    const texts = [JSON.stringify(job("running")), JSON.stringify(job("running", { step: "check_the_masked_file", rows: 100_000, pid: 12_345 }))];
    await writeFile(file, texts[0]!);
    let stop = false;
    let replaced = 0;
    const writer = (async () => {
      while (!stop) {
        await writeFile(`${file}.tmp`, texts[replaced % 2]!);
        await rename(`${file}.tmp`, file);
        replaced++;
      }
    })();
    let bad = 0;
    for (let i = 0; i < 4_000; i++) if ((await readSmallJson(file)) === undefined) bad++;
    stop = true;
    await writer;
    expect(replaced).toBeGreaterThan(500);
    expect(bad).toBe(0);
  }, 60_000);

  it("a named pipe or a link in its place is refused at once, never waited on", async () => {
    const pipe = path.join(home, "pipe.json");
    execFileSync("mkfifo", [pipe]);
    const slow = new Promise((resolve) => setTimeout(() => resolve("waited"), 2_000));
    expect(await Promise.race([readSmallJson(pipe), slow])).toBeUndefined();
    await writeFile(path.join(home, "real.json"), "{}");
    await symlink(path.join(home, "real.json"), path.join(home, "link.json"));
    expect(await readSmallJson(path.join(home, "link.json"))).toBeUndefined();
  });
});

describe("item 3: job.json there but not readable is a state of its own", () => {
  it.each([["{not json"], [JSON.stringify(job("paused"))]])("%s: not a run whose Inspect has not started", async (text) => {
    const dir = await writeRun(home, RUN_A, runRecord(RUN_A), { raw: true, bundle: ["profile.json", "findings.json", "columns.json"] });
    await writeFile(path.join(dir, "job.json"), text);
    const state = await stateOf();
    expect(runPanel(state)).toEqual({ kind: "job_unreadable" });
    // Nor is the review offered: Mask does not read "Ready for review".
    expect(state.run.stage.current.status).toBe("unknown");
    expect(state.run.stage.steps.map((s) => s.status)).not.toContain("review");
    expect(rawFileView(state, null)).toBeNull();
  });

  it("run.json unreadable says whether a job runs, or whether that is not known", async () => {
    const dir = await writeRun(home, RUN_A, "{not json", { raw: true });
    expect(await readRunState(home, RUN_A)).toEqual({ kind: "unreadable", jobMayRun: false });
    await writeFile(path.join(dir, "job.json"), JSON.stringify(job("running")));
    expect(await readRunState(home, RUN_A)).toEqual({ kind: "unreadable", jobMayRun: true });
    await writeFile(path.join(dir, "job.json"), "{");
    expect(await readRunState(home, RUN_A)).toEqual({ kind: "unreadable", jobMayRun: true });
    await writeFile(path.join(dir, "job.json"), JSON.stringify(job("done")));
    expect(await readRunState(home, RUN_A)).toEqual({ kind: "unreadable", jobMayRun: false });
  });

  it("the list still shows the run, and still counts an unreadable run.json", async () => {
    const dir = await writeRun(home, RUN_A, runRecord(RUN_A), { raw: true });
    await writeFile(path.join(dir, "job.json"), "{");
    await writeRun(home, RUN_B, "{");
    const { runs, unreadable } = await listRuns(home);
    expect(runs.map((r) => [r.runId, r.stage.current.status])).toEqual([[RUN_A, "unknown"]]);
    expect(unreadable).toBe(1);
  });
});

describe("item 7: raw/ that cannot be read is not an empty one", () => {
  it("says it is not known, offers nothing that needs the file, and never that the file is gone", async () => {
    const dir = await writeRun(home, RUN_A, runRecord(RUN_A), { raw: true, job: job("failed") });
    await chmod(path.join(dir, "raw"), 0);
    try {
      const state = await stateOf();
      const record = { kind: "deleted", sha256: "a".repeat(64), sizeBytes: 1, deletedAt: "2026-12-26T09:00:00+00:00", when: "after_job" } as const;
      for (const r of [null, record, { kind: "already_absent" } as const]) expect(rawFileView(state, r)).toEqual({ kind: "unknown" });
      const expired = { expiredAt: null, idleLimitMinutes: null, rawDeleted: true };
      expect(expiredWords(expired, rawFileView({ ...state, job: null, expired }, null))).toBe("Expired, raw file could not be confirmed deleted");
      await rm(path.join(dir, "job.json"));
      const waiting = await stateOf();
      expect(runPanel(waiting)).toBeNull();
      expect(rawFileView(waiting, null)).toEqual({ kind: "unknown" });
      expect(waiting.run.stage.steps[0]).toEqual({ name: "Upload", status: "done" });
    } finally {
      await chmod(path.join(dir, "raw"), 0o700);
    }
  });
});

describe("item 8: the bytes sent are the bytes checked", () => {
  // An edit in place, of the same length, after the check and before the bytes are read.
  const edit = (file: string, at: number) => {
    const handle = openSync(file, "r+");
    writeSync(handle, "X", at);
    closeSync(handle);
  };
  it.each([
    ["one chunk", 100, 50],
    ["several chunks, the last one edited", 700_000, 699_000],
    ["several chunks, one in the middle edited", 700_000, 300_000],
  ])("%s: an edit during the send breaks the transfer before its last piece", async (_, size, at) => {
    const dir = await writeRun(home, RUN_A, runRecord(RUN_A), { job: job("done") });
    await writeExports(dir, { "masked.csv": Buffer.alloc(size, "a") });
    const opened = await openDownload(home, RUN_A, "masked");
    if (opened.kind !== "ok") throw new Error(opened.kind);
    edit(path.join(dir, "bundle", "masked.csv"), at);
    const reader = opened.body().getReader();
    let got = 0;
    await expect(
      (async () => {
        for (;;) {
          const { done, value } = await reader.read();
          if (done) return "whole";
          got += value.length;
        }
      })(),
    ).rejects.toThrow("The file could not be read to its end.");
    expect(got).toBeLessThan(size);
  });
  it("an unchanged file arrives whole", async () => {
    const dir = await writeRun(home, RUN_A, runRecord(RUN_A), { job: job("done") });
    const bytes = Buffer.alloc(700_000, "0123456789abcdef");
    await writeExports(dir, { "masked.csv": bytes });
    const opened = await openDownload(home, RUN_A, "masked");
    if (opened.kind !== "ok") throw new Error(opened.kind);
    expect(Buffer.from(await new Response(opened.body()).arrayBuffer()).equals(bytes)).toBe(true);
  });
});

// Item 15.
const sent = vi.hoisted(() => ({ headers: new Headers() }));
vi.mock("next/headers", () => ({ headers: async () => sent.headers }));
vi.mock("next/navigation", () => ({ redirect: (to: string) => `redirected ${to}`, RedirectType: { replace: "replace" } }));

describe("item 15: only PrepGate's own page may ask for a delete", () => {
  it.each([
    [{}, false],
    [{ origin: "null" }, false],
    [{ origin: "http://evil.test" }, false],
    [{ origin: "http://127.0.0.1:3001" }, false],
    [{ origin: "https://127.0.0.1:3000" }, false],
    [{ "sec-fetch-site": "cross-site" }, false],
    [{ "sec-fetch-site": "none" }, false],
    [{ origin: "http://127.0.0.1:3000", "sec-fetch-site": "cross-site" }, false],
    [{ origin: "http://127.0.0.1:3000" }, true],
    [{ "sec-fetch-site": "same-origin" }, true],
  ] as [Record<string, string>, boolean][])("%o: %s", async (headers, passes) => {
    const engine = await startFakeEngine("0.1.0", 5_000, { home });
    vi.stubEnv("PREPGATE_HOME", home);
    vi.stubEnv("PREPGATE_ENGINE_URL", engine.url);
    try {
      await writeRun(home, RUN_A, runRecord(RUN_A), { raw: true });
      sent.headers = new Headers({ host: "127.0.0.1:3000", ...headers });
      const { deleteRun: action } = await import("@/app/runs/[runId]/actions");
      const answer = (await action(RUN_A)) as unknown;
      expect(engine.requests.filter((r) => r.method === "DELETE")).toHaveLength(passes ? 1 : 0);
      if (passes) expect(answer).toBe(`redirected /?deleted=${RUN_A}`);
      else expect(answer).toEqual({ what: "This was not asked from PrepGate's own page. Nothing was deleted.", next: "Open the run and use its delete button." });
    } finally {
      vi.unstubAllEnvs();
      await engine.close();
    }
  });
});

describe("item 1: a store the engine will not delete in", () => {
  it("is its own answer, and says nothing was deleted", async () => {
    const engine = await startFakeEngine("0.1.0", 5_000, { home });
    try {
      await writeRun(home, RUN_A, runRecord(RUN_A), { raw: true });
      engine.setDelete({ status: 500, code: "HTTP_DELETE_UNAVAILABLE" });
      expect(await deleteRun(RUN_A, { home, env: { PREPGATE_ENGINE_URL: engine.url }, postTimeoutMs: 500 })).toEqual({ kind: "unavailable" });
    } finally {
      await engine.close();
    }
  });
});

describe("items 20 and 26: the engine's own delete records", () => {
  // Written by the engine's real code: engine/tests/test_delete_record_fixture.py keeps them so.
  const records = JSON.parse(readFileSync(path.join(WEB, "tests", "fixtures", "delete-records", "engine.json"), "utf8")) as Record<string, { run_id: string }>;
  const put = async (record: { run_id: string }) => {
    await mkdir(path.join(home, "deleted-runs"), { recursive: true });
    await writeFile(path.join(home, "deleted-runs", `${record.run_id}.json`), JSON.stringify(record));
  };

  it("deleted, with the raw file's own facts; not confirmed; not finished: each is read as what it is", async () => {
    for (const record of Object.values(records)) await put(record);
    const { deleted, not_confirmed, not_finished } = records as { [k: string]: { run_id: string; raw_file?: { sha256: string | null } | null } };
    expect(deleted!.raw_file!.sha256).toMatch(/^[0-9a-f]{64}$/);
    expect(await readDeletedRun(home, deleted!.run_id)).toEqual({ state: "deleted", rawUnconfirmed: false });
    expect(await readDeletedRun(home, not_confirmed!.run_id)).toEqual({ state: "deleted", rawUnconfirmed: true });
    expect(await readDeletedRun(home, not_finished!.run_id)).toMatchObject({ state: "not_finished" });
    expect((await readUnfinishedDeletes(home)).map((d) => d.runId)).toEqual([not_finished!.run_id]);
  });

  it("every unfinished delete is listed, files left or not, and a claim about files only when some are there", async () => {
    await writeRun(home, RUN_A, runRecord(RUN_A));
    await put(deleteRecord(RUN_A, false) as { run_id: string });
    const aside = "c".repeat(32);
    await mkdir(path.join(home, "deleting", aside), { recursive: true });
    await put(deleteRecord(aside, false) as { run_id: string });
    await put(deleteRecord(RUN_B, false) as { run_id: string });
    await writeFile(path.join(home, "deleted-runs", `.${RUN_B}.json.0123456789abcdef.tmp`), "{");
    const list = await readUnfinishedDeletes(home);
    expect(list.map((d) => [d.runId, d.run.state === "not_finished" && d.run.filesLeft])).toEqual([
      [RUN_A, true],
      [RUN_B, false],
      [aside, true],
    ]);
    const lines = list.map((d) => deletedLine(d.runId, d.run));
    expect(lines[0]).toBe("Run 0a1b2c3d is not fully deleted. Some of its files are still on this computer. The engine tries again each minute while it is running.");
    expect(lines[1]).toBe("The delete of run 1b2c3d4e is not finished. The engine tries again each minute while it is running.");
    for (const line of lines) expect(bannedWordsIn(line)).toEqual([]);
  });

  it("a place that cannot be looked at is neither files left nor a deleted run", async () => {
    await writeRun(home, RUN_B, runRecord(RUN_B));
    await put(deleteRecord(RUN_A, false) as { run_id: string });
    await put(deleteRecord(RUN_B, true) as { run_id: string });
    await chmod(path.join(home, "runs"), 0);
    try {
      expect(await readDeletedRun(home, RUN_A)).toEqual({ state: "not_finished", filesLeft: false });
      expect(await readDeletedRun(home, RUN_B)).toBeNull();
    } finally {
      await chmod(path.join(home, "runs"), 0o700);
    }
  });

  it("no folder of records is no unfinished delete", async () => {
    expect(await readUnfinishedDeletes(home)).toEqual([]);
  });
});

describe("items 25 and 27: the words of an expired run", () => {
  const expired = (minutes: unknown, rawDeleted: boolean | null = true) => parseExpired({ schema: 1, expired_at: "2026-12-26T10:00:00+00:00", idle_limit_minutes: minutes, raw_deleted: rawDeleted });
  it.each([
    [120, "This run passed its 2-hour limit before Apply was started."],
    [60, "This run passed its 1-hour limit before Apply was started."],
    [90, "This run passed its 90-minute limit before Apply was started."],
    [1, "This run passed its 1-minute limit before Apply was started."],
    [1440, "This run passed its 24-hour limit before Apply was started."],
    ["x", "This run passed its time limit before Apply was started."],
    [0, "This run passed its time limit before Apply was started."],
  ])("idle_limit_minutes %s", (minutes, words) => {
    expect(expiredSentence(expired(minutes), null)).toBe(`${words} Apply is not offered. To mask this file, start a new run with it.`);
  });
  it("the heading agrees with what is in the folder", async () => {
    const dir = await writeRun(home, RUN_A, runRecord(RUN_A), { raw: true });
    for (const mark of [true, false, null]) {
      await writeFile(path.join(dir, "expired.json"), JSON.stringify({ schema: 1, expired_at: "2026-12-26T10:00:00+00:00", idle_limit_minutes: 120, raw_deleted: mark }));
      const state = await stateOf();
      expect(expiredWords(state.expired!, rawFileView(state, await readRawRecord(home, RUN_A)))).toBe("Expired, raw file still in the run folder");
    }
    await rm(path.join(dir, "raw", "synthetic_tape.csv"));
    const state = await stateOf();
    expect(expiredWords(state.expired!, rawFileView(state, null))).toBe("Expired, raw file deletion not confirmed yet");
  });
});

it("item 3: scores.json goes through the same reader", async () => {
  await writeRun(home, RUN_A, runRecord(RUN_A), { bundle: ["other.json"] });
  expect(await readScores(home, RUN_A)).toEqual({ kind: "missing" });
  await symlink(path.join(home, "none.json"), path.join(home, "runs", RUN_A, "bundle", "scores.json"));
  expect(await readScores(home, RUN_A)).toEqual({ kind: "unreadable" });
});
