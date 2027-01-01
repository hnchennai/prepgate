import { mkdir, mkdtemp, symlink, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

/** Synthetic run records only. No cell values, no real names. */
export const RUN_A = "0a1b2c3d4e5f60718293a4b5c6d7e8f9";
export const RUN_B = "1b2c3d4e5f60718293a4b5c6d7e8f9a0";
export const RUN_C = "2c3d4e5f60718293a4b5c6d7e8f9a0b1";
export const RUN_BAD_JSON = "3d4e5f60718293a4b5c6d7e8f9a0b1c2";
export const RUN_WRONG_SCHEMA = "4e5f60718293a4b5c6d7e8f9a0b1c2d3";
export const RUN_ID_MISMATCH = "5f60718293a4b5c6d7e8f9a0b1c2d3e4";
export const RUN_NO_RECORD = "60718293a4b5c6d7e8f9a0b1c2d3e4f5";
export const RUN_BLANK = "718293a4b5c6d7e8f9a0b1c2d3e4f506";

export function runRecord(runId: string, overrides: Record<string, unknown> = {}) {
  return {
    schema: 1,
    run_id: runId,
    created_at: "2026-10-31T08:52:00Z",
    dataset_name: "Synthetic retail book",
    source_system: "Synthetic LOS",
    owner: "Demo owner",
    as_of: "2026-10-31",
    ...overrides,
  };
}

export async function makeHome(): Promise<string> {
  return mkdtemp(path.join(os.tmpdir(), "prepgate-web-test-"));
}

export async function writeRun(
  home: string,
  runId: string,
  record: unknown,
  extra: { raw?: boolean; job?: unknown; bundle?: string[] } = {},
): Promise<string> {
  const dir = path.join(home, "runs", runId);
  await mkdir(dir, { recursive: true });
  if (record !== undefined) {
    await writeFile(path.join(dir, "run.json"), typeof record === "string" ? record : JSON.stringify(record));
  }
  if (extra.raw) {
    await mkdir(path.join(dir, "raw"), { recursive: true });
    await writeFile(path.join(dir, "raw", "synthetic_tape.csv"), "loan_id\nSYN0001\n");
  }
  if (extra.job !== undefined) {
    await writeFile(path.join(dir, "job.json"), JSON.stringify(extra.job));
  }
  if (extra.bundle) {
    await mkdir(path.join(dir, "bundle"), { recursive: true });
    for (const name of extra.bundle) await writeFile(path.join(dir, "bundle", name), "{}");
  }
  return dir;
}

/** A home with three good runs, unreadable records, and folders that are not runs. */
export async function makeMixedHome(): Promise<string> {
  const home = await makeHome();
  await writeRun(home, RUN_A, runRecord(RUN_A, { dataset_name: "Oldest synthetic book", created_at: "2026-10-01T04:30:00Z" }));
  await writeRun(home, RUN_B, runRecord(RUN_B, { dataset_name: "Newest synthetic book", created_at: "2026-11-02T10:15:00Z" }), {
    raw: true,
    job: { schema: 1, job: "inspect", state: "running", error_code: null, started_at: "2026-11-02T10:16:00Z", finished_at: null },
  });
  await writeRun(home, RUN_C, runRecord(RUN_C, { dataset_name: "Middle synthetic book", created_at: "2026-10-31T08:52:00Z" }), {
    raw: true,
  });
  await writeRun(
    home,
    RUN_BLANK,
    runRecord(RUN_BLANK, { dataset_name: "Blank fields synthetic book", created_at: "2026-09-01T04:30:00Z", source_system: "", owner: "  " }),
    { raw: true, bundle: ["profile.json", "findings.json", "columns.json"] },
  );
  await writeRun(home, RUN_BAD_JSON, "{not json");
  await writeRun(home, RUN_WRONG_SCHEMA, runRecord(RUN_WRONG_SCHEMA, { schema: 2 }));
  await writeRun(home, RUN_ID_MISMATCH, runRecord(RUN_A));
  await writeRun(home, RUN_NO_RECORD, undefined);
  // Not run ids: ignored, not counted.
  await writeRun(home, "not-a-run", runRecord(RUN_A));
  // 31 characters. (An upper case copy would clash with RUN_A on a case-insensitive disk.)
  await writeRun(home, RUN_A.slice(1), runRecord(RUN_A.slice(1)));
  await writeFile(path.join(home, "runs", "notes.txt"), "a stray file");
  // A symlink with a valid run id name is not a run folder.
  await symlink(path.join(home, "runs", RUN_A), path.join(home, "runs", "7f8e9d0c1b2a39485766554433221100"));
  return home;
}
