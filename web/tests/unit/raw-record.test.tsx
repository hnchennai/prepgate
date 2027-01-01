import { readFileSync } from "node:fs";
import { mkdir, rename, rm, symlink, writeFile } from "node:fs/promises";
import path from "node:path";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { RawFilePanel } from "@/app/runs/[runId]/raw-file-panel";
import { rawFileView, type RawRecord, type RawState } from "@/lib/raw-record";
import { describeCode } from "@/lib/error-codes";
import { expiredWords, stoppedWords } from "@/lib/run-view";
import { LINEAGE_TAIL_BYTES, rawFileEvents, readRawRecord } from "@/lib/server/raw-record";
import type { Job } from "@/lib/stage";
import { bannedWordsIn } from "../helpers/banned";
import { makeHome, RUN_A, runRecord, writeRun } from "../helpers/fixtures";
import { deleted, lineageOf, notDeleted, other, writeLineage } from "../helpers/lineage";
import { WEB } from "../helpers/source";

// Slice 5b, part B: what the run page says of the uploaded file, from the engine's own record.

const SHA = "a".repeat(64);
const AT = "2026-12-26T16:14:38+00:00";
const raw_deletion = (overrides: Record<string, unknown> = {}) => ({ schema: 1, job: "inspect", when: "after_job", deleted_at: AT, sha256: "c".repeat(64), size_bytes: 9, verified_absent: true, reason: null, ...overrides });

let home: string;
let dir: string;
beforeEach(async () => {
  home = await makeHome();
  dir = await writeRun(home, RUN_A, runRecord(RUN_A));
});
afterEach(() => rm(home, { recursive: true, force: true }));

const read = async (lineage: string | null, record?: unknown): Promise<RawRecord | null> => {
  if (lineage !== null) await writeLineage(dir, lineage);
  if (record !== undefined) await writeFile(path.join(dir, "raw_deletion.json"), typeof record === "string" ? record : JSON.stringify(record));
  return readRawRecord(home, RUN_A);
};
const DELETED = { kind: "deleted", sha256: SHA, sizeBytes: 40_826_453, deletedAt: AT, when: "end_of_apply" };

describe("criterion 8: reading the record", () => {
  it("reads the engine's own lines: the last four of a demo tape's lineage", () => {
    const tail = readFileSync(path.join(WEB, "tests", "fixtures", "raw-record", "lineage_tail.jsonl"), "utf8");
    // Cut from a longer log, so its first line is taken as the end of one that started before.
    const events = rawFileEvents(Buffer.from(tail), false);
    expect(events).toHaveLength(1);
    expect(events![0]).toMatchObject({ operation: "raw_file_deleted", parameters: { size_bytes: 40826453, verified_absent: true, when: "end_of_apply" } });
  });

  it("from an intact lineage, with the pack's events after it", async () => {
    expect(await read(lineageOf(other(), deleted(), other(1), other(2)))).toEqual(DELETED);
  });

  it("from raw_deletion.json when there is no lineage, or one that is not intact", async () => {
    const FROM_FILE = { kind: "deleted", sha256: "c".repeat(64), sizeBytes: 9, deletedAt: AT, when: "after_job" };
    expect(await read(null, raw_deletion())).toEqual(FROM_FILE);
    const good = lineageOf(other(), deleted(), other(1));
    const lines = good.split(/(?<=\n)/);
    for (const [what, broken] of [
      ["one digit changed", good.replace("40826453", "40826454")],
      ["a line cut out", lines[0]! + lines[2]!],
      ["the first line cut off", lines[1]! + lines[2]!],
      ["a torn last line", good.slice(0, -10)],
      ["not JSON", "{broken\n"],
    ] as const) {
      expect(await read(broken), what).toEqual(FROM_FILE);
    }
  });

  it("reads the end of a long log only, and the record is there", async () => {
    const many = Array.from({ length: 1200 }, (_, n) => other(n));
    const text = lineageOf(...many, deleted(), other(1), other(2));
    expect(text.length).toBeGreaterThan(2 * LINEAGE_TAIL_BYTES);
    expect(await read(text)).toEqual(DELETED);
  });

  it("a retry that deleted after a failure shows as deleted; a failure alone does not", async () => {
    expect(await read(lineageOf(notDeleted("delete_failed"), deleted({ when: "after_job" })))).toEqual({ ...DELETED, when: "after_job" });
    expect(await read(lineageOf(notDeleted("other_links", null)))).toEqual({ kind: "not_deleted" });
    // The retry was recorded beside a log broken meanwhile.
    expect(await read(lineageOf(notDeleted("delete_failed")), raw_deletion())).toMatchObject({ kind: "deleted", sha256: "c".repeat(64) });
    await rm(path.join(dir, "bundle"), { recursive: true });
    expect(await read(null, raw_deletion({ verified_absent: false, reason: "delete_failed", sha256: null, size_bytes: null, deleted_at: null }))).toEqual({ kind: "not_deleted" });
  });

  it("more than one file: no single hash", async () => {
    expect(await read(lineageOf(deleted({ sha256: "b".repeat(64) }), deleted({ deleted_at: "2026-12-26T16:20:00+00:00" })))).toEqual({ kind: "several", deletedAt: "2026-12-26T16:20:00+00:00", when: "end_of_apply" });
    await rm(path.join(dir, "bundle"), { recursive: true });
    expect(await read(null, raw_deletion({ sha256: null, size_bytes: null }))).toEqual({ kind: "several", deletedAt: AT, when: "after_job" });
  });

  it("already gone when the engine came for it: no hash, and no claim to have deleted it", async () => {
    expect(await read(lineageOf(notDeleted("already_absent", "idle_limit")))).toEqual({ kind: "already_absent" });
    await rm(path.join(dir, "bundle"), { recursive: true });
    expect(await read(null, raw_deletion({ when: "idle_limit", deleted_at: null, sha256: null, size_bytes: null, reason: "already_absent" }))).toEqual({ kind: "already_absent" });
  });

  // Slice 5b, fix round 6: C2 and C3.
  it.each([
    ["moved", "moved"],
    ["raw_folder_missing", "folder_missing"],
  ])("%s has a kind of its own, and a deletion after it wins", async (reason, kind) => {
    expect(await read(lineageOf(notDeleted(reason, "idle_limit")))).toEqual({ kind });
    expect(await read(lineageOf(notDeleted(reason, "idle_limit"), deleted()))).toMatchObject({ kind: "deleted" });
    await rm(path.join(dir, "bundle"), { recursive: true });
    expect(await read(null, raw_deletion({ when: "idle_limit", deleted_at: null, sha256: null, size_bytes: null, verified_absent: false, reason }))).toEqual({ kind });
  });

  const OFF_SHAPE: [string, Record<string, unknown>][] = [
    ["a hash that is no hash", { sha256: "A".repeat(64) }],
    ["a size below zero", { size_bytes: -1 }],
    ["a size as text", { size_bytes: "9" }],
    ["a hash with no size", { size_bytes: null }],
    ["a time with no zone", { deleted_at: "2026-12-26T16:14:38" }],
    ["no time", { deleted_at: null }],
    ["a word outside the list", { when: "PATIENT NAME" }],
    ["verified_absent as text", { verified_absent: "true" }],
  ];
  it.each(OFF_SHAPE)("a record off its shape shows nothing from it: %s", async (_, overrides) => {
    expect(await read(lineageOf(deleted(overrides)))).toBeNull();
    await rm(path.join(dir, "bundle"), { recursive: true });
    expect(await read(null, raw_deletion(overrides))).toBeNull();
  });

  it("an unverified deletion in lineage is never a deletion", async () => {
    expect(await read(lineageOf(deleted({ verified_absent: false })))).toBeNull();
  });

  it("no record, a link in place of the log, a broken file: null", async () => {
    expect(await read(null)).toBeNull();
    expect(await read(null, "{")).toBeNull();
    await writeLineage(dir, lineageOf(deleted()));
    await rename(path.join(dir, "bundle", "lineage.jsonl"), path.join(home, "elsewhere.jsonl"));
    await symlink(path.join(home, "elsewhere.jsonl"), path.join(dir, "bundle", "lineage.jsonl"));
    expect(await readRawRecord(home, RUN_A)).toBeNull();
    await rm(path.join(dir, "bundle"), { recursive: true });
    await mkdir(path.join(home, "b2"));
    await rename(path.join(home, "elsewhere.jsonl"), path.join(home, "b2", "lineage.jsonl"));
    await symlink(path.join(home, "b2"), path.join(dir, "bundle"));
    expect(await readRawRecord(home, RUN_A)).toBeNull();
    expect(await readRawRecord(home, "../runs")).toBeNull();
  });
});

const job = (state: Job["state"], kind: Job["job"] = "inspect"): Job => ({ schema: 1, job: kind, state, error_code: null, started_at: AT, finished_at: AT, step: null, rows: null });
const state = (partial: Partial<RawState>): RawState => ({ job: null, expired: null, hasRawFile: false, uploaded: true, ...partial });
const D: RawRecord = { kind: "deleted", sha256: SHA, sizeBytes: 40_826_453, deletedAt: AT, when: "end_of_apply" };
const text = (html: string) => html.replace(/<[^>]+>/g, " ").replace(/&#x27;/g, "'").replace(/\s+/g, " ").trim();
const show = (s: RawState, record: RawRecord | null) => {
  const view = rawFileView(s, record);
  return view === null ? null : text(renderToStaticMarkup(<RawFilePanel view={view} />));
};

describe("criterion 7: what the page says", () => {
  it("a deleted file: the whole hash in mono, the size, the time in IST, why, and that it was checked", () => {
    const view = rawFileView(state({ job: job("done", "apply") }), D)!;
    const html = renderToStaticMarkup(<RawFilePanel view={view} />);
    expect(html).toMatch(new RegExp(`<dd class="[^"]*font-mono[^"]*"[^>]*>${SHA}</dd>`));
    expect(text(html)).toBe(
      `Raw file The uploaded file was deleted, and the engine checked it is gone. SHA-256 (file fingerprint) ${SHA} Size 38.9 MB (4,08,26,453 bytes) Deleted 26 Dec 2026, 21:44 IST Why Apply no longer needed the file.`,
    );
  });

  it.each([
    ["end_of_apply", job("done", "apply"), "Apply no longer needed the file."],
    // Apply deleted the file and then failed: "Apply finished" would not be true (fix round 5, S5).
    ["end_of_apply", job("failed", "apply"), "Apply no longer needed the file."],
    ["after_failure", job("failed", "apply"), "Apply failed."],
    ["after_failure", job("cancelled", "apply"), "Apply was cancelled."],
    ["after_job", job("failed"), "Inspect failed."],
    ["after_job", job("cancelled"), "Inspect was cancelled."],
    ["after_job", job("done", "apply"), "The job had ended."],
    ["idle_limit", null, "This run passed its time limit before Apply was started."],
    ["run_deleted", job("done"), "A person asked to delete the run."],
  ] as const)("why, for %s", (when, j, words) => {
    expect(show(state({ job: j }), { ...D, when })).toContain(`Why ${words}`);
  });

  it("nothing while a job runs, for a run with no upload, or while the file waits for its next step", () => {
    expect(show(state({ job: job("running", "apply") }), D)).toBeNull();
    // Whether a job runs is not known, so neither is whether the record is final.
    expect(show(state({ jobUnreadable: true }), D)).toBeNull();
    expect(show(state({ uploaded: false }), null)).toBeNull();
    // An ended or expired run with no raw/ folder at all did have a file: the page still says so.
    expect(show(state({ uploaded: false, job: job("failed") }), null)).toContain("No record of its deletion could be read.");
    expect(show(state({ hasRawFile: true }), null)).toBeNull();
    expect(show(state({ hasRawFile: true, job: job("done") }), null)).toBeNull();
  });

  const NO_HASH: [string, RawState, RawRecord | null, string][] = [
    ["still there", state({ hasRawFile: true, job: job("failed") }), null, "The uploaded file is still in this run's folder. The engine tries to delete it each minute while it is running."],
    ["still there, whatever a record says", state({ hasRawFile: true, job: job("failed") }), D, "The uploaded file is still in this run's folder. The engine tries to delete it each minute while it is running."],
    ["being deleted", state({ expired: { expiredAt: AT, idleLimitMinutes: 120, rawDeleted: null } }), null, "The deletion is not confirmed yet. Reload the page to check."],
    ["several", state({ job: job("failed") }), { kind: "several", deletedAt: AT, when: "after_job" }, "This run held more than one file. All were deleted, and the engine checked they are gone. No single hash is shown."],
    ["already gone", state({ expired: { expiredAt: AT, idleLimitMinutes: 120, rawDeleted: true } }), { kind: "already_absent" }, "The uploaded file was already gone when the engine came to delete it, so its hash and size are not known."],
    ["not deleted by the engine, and gone", state({ job: job("failed") }), { kind: "not_deleted" }, "The uploaded file is no longer in this run's folder, and the engine's record says it did not delete it."],
    ["moved by another program", state({ job: job("failed") }), { kind: "moved" }, "The engine could not confirm that the uploaded file was deleted. Another program moved it or gave it a second name at that moment, or this disk cannot confirm a deletion. Look for the file on this computer. If it is there, delete it by hand."],
    ["no folder to look in", state({ expired: { expiredAt: AT, idleLimitMinutes: 120, rawDeleted: false } }), { kind: "folder_missing" }, "The folder that held the uploaded file was not in this run's folder when the engine came to delete it, so the file was not deleted. If the folder is put back, the engine deletes the file. If not, look for the file on this computer and delete it by hand."],
    ["no record", state({ job: job("failed") }), null, "The uploaded file is no longer in this run's folder. No record of its deletion could be read."],
  ];
  it.each(NO_HASH)("%s: said exactly, with no hash and no claim", (_, s, record, words) => {
    const shown = show(s, record)!;
    expect(shown).toContain(words);
    expect(shown).not.toMatch(/[0-9a-f]{64}/);
    expect(shown).not.toContain("SHA-256");
    if (record?.kind !== "several") expect(shown).not.toContain("checked");
  });

  it("no banned word and no em dash in any of it", () => {
    for (const [, s, record] of [...NO_HASH, ["", state({ job: job("failed") }), D, ""] as const]) {
      const shown = show(s, record)!;
      expect(bannedWordsIn(shown)).toEqual([]);
      expect(shown).not.toContain("\u2014");
    }
  });
});

describe("criterion 9: the expired line agrees with the record", () => {
  const line = (rawDeleted: boolean | null, record: RawRecord | null, hasRawFile = false) => {
    const expired = { expiredAt: AT, idleLimitMinutes: 120, rawDeleted };
    return expiredWords(expired, rawFileView(state({ expired, hasRawFile }), record));
  };
  it("says deleted, still there, or not confirmed yet, as the folder and the mark have it", () => {
    expect(line(true, { ...D, when: "idle_limit" })).toBe("Expired, raw file deleted");
    for (const mark of [false, null]) expect(line(mark, null, true)).toBe("Expired, raw file still in the run folder");
    expect(line(null, null)).toBe("Expired, raw file deletion not confirmed yet");
  });
  it("a record of the deletion wins over a mark not yet updated", () => {
    for (const mark of [null, false]) expect(line(mark, { ...D, when: "idle_limit" })).toBe("Expired, raw file deleted");
  });
  it("never says deleted while a file is there, or when no record says the engine deleted it", () => {
    expect(line(true, { ...D, when: "idle_limit" }, true)).toBe("Expired, raw file still in the run folder");
    expect(line(true, { kind: "already_absent" })).toBe("Expired, raw file no longer in the run folder");
    expect(line(true, null)).toBe("Expired, raw file no longer in the run folder");
    for (const kind of ["not_deleted", "moved", "folder_missing"] as const) expect(line(false, { kind })).toBe("Expired, raw file no longer in the run folder");
  });
});


describe("criterion 9: a stopped job's words agree with the record", () => {
  const stopped = (code: string | null, state: "failed" | "cancelled" = "failed") => ({ kind: "stopped" as const, job: "apply" as const, state, code, hasResults: false });
  const DELETED_SINCE = rawFileView(state({ job: job("failed", "apply") }), D);
  it.each(["RAW_DELETE_FAILED", "RAW_DELETE_UNCONFIRMED"])("%s, and deleted since: it no longer sends a person to delete the file by hand", (code) => {
    expect(stoppedWords(stopped(code), DELETED_SINCE)).toEqual({
      // Apply may have deleted it itself, so nothing says that it could not (fix round 5, N3).
      what: "The engine had not confirmed that the uploaded file was deleted when the job ended. It has confirmed it since.",
      next: "Start a new run to check the file again.",
    });
    for (const view of [rawFileView(state({ hasRawFile: true, job: job("failed", "apply") }), null), null]) expect(stoppedWords(stopped(code), view)).toEqual(describeCode(code));
  });
  // The engine has nothing to try again when the file is not there (slice 5b, fix round 6, N2).
  it("RAW_DELETE_FAILED agrees with the panel: the engine tries again while the file is there, and by hand comes last", () => {
    const STILL_THERE = rawFileView(state({ hasRawFile: true, job: job("failed", "apply") }), null);
    const words = stoppedWords(stopped("RAW_DELETE_FAILED"), STILL_THERE);
    expect(words).toEqual({
      what: "The uploaded file could not be deleted, or the engine could not confirm that it is gone.",
      next: "If the file is still in the run folder, the engine tries again each minute while it is running. If it stays there, delete it by hand.",
    });
    expect(bannedWordsIn(`${words.what} ${words.next}`)).toEqual([]);
  });
  it("any other ending keeps its own words", () => {
    expect(stoppedWords(stopped("FILE_EMPTY"), DELETED_SINCE)).toEqual(describeCode("FILE_EMPTY"));
    expect(stoppedWords(stopped(null, "cancelled"), DELETED_SINCE)).toEqual({ what: "Apply was stopped before it finished.", next: "Start a new run to check the file again." });
  });
});
