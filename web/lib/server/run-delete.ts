import "server-only";
import { lstat, readdir } from "node:fs/promises";
import path from "node:path";
import type { DeletedRun } from "@/lib/deleted-run";
import { isRunId } from "@/lib/run-id";
import { isRecord } from "@/lib/run-records";
import { callEngine, engineCode } from "./engine";
import { mapWithLimit, readRunState, readSmallJson } from "./run-store";
import type { UploadDeps } from "./upload";

// Deleting a run (slice 5b, D71 and D73). The engine does it: the web never deletes a file itself.

const MAX_RECORD_BYTES = 4096;

export type DeleteResult =
  | { kind: "deleted" }
  /** The delete began and has not ended. The engine tries again. */
  | { kind: "unfinished" }
  /** The engine will not delete in this store, or could not write its record. Nothing was deleted. */
  | { kind: "unavailable" }
  | { kind: "job_running" }
  | { kind: "busy" }
  | { kind: "not_found" }
  /** Nothing listens at the engine's address, so nothing was asked. */
  | { kind: "engine_down" }
  /** No answer in time, or the connection dropped: it may have begun. */
  | { kind: "no_answer" }
  | { kind: "engine_error"; code: string };

export async function deleteRun(runId: string, deps: Pick<UploadDeps, "home" | "env" | "postTimeoutMs">): Promise<DeleteResult> {
  if (!isRunId(runId)) return { kind: "not_found" };
  const answer = await callEngine("DELETE", `/runs/${runId}`, deps.env, { timeoutMs: deps.postTimeoutMs });
  if (!answer.reached) return { kind: answer.why === "refused" ? "engine_down" : "no_answer" };
  if (answer.status === 200 && answer.body?.run_id === runId && answer.body.state === "deleted") return { kind: "deleted" };
  if (answer.status === 404) return { kind: "not_found" };
  if (answer.status === 409) {
    // The engine's own sentence is never shown (2b contract), so why is read from the run's record.
    const lookup = await readRunState(deps.home, runId);
    return { kind: lookup.kind === "found" && lookup.state.job?.state === "running" ? "job_running" : "busy" };
  }
  const code = engineCode(answer.body);
  if (code === "HTTP_DELETE_UNFINISHED") return { kind: "unfinished" };
  return code === "HTTP_DELETE_UNAVAILABLE" ? { kind: "unavailable" } : { kind: "engine_error", code };
}

/** Whether something is at the path, a link included, or that the place cannot be looked at. */
async function lookAt(file: string): Promise<"there" | "absent" | "unknown"> {
  try {
    await lstat(file);
    return "there";
  } catch (error) {
    return (error as NodeJS.ErrnoException)?.code === "ENOENT" ? "absent" : "unknown";
  }
}

/**
 * What the record of a deleted run says, or null when it says nothing that can be shown. "Deleted"
 * also needs no run folder to be there now, so the line is true whenever it is read: on a reload,
 * from a shared link, or long after.
 */
export async function readDeletedRun(home: string, runId: unknown): Promise<DeletedRun | null> {
  if (!isRunId(runId)) return null;
  const record = await readSmallJson(path.join(home, "deleted-runs", `${runId}.json`), MAX_RECORD_BYTES);
  if (!isRecord(record) || record.schema !== 1 || record.run_id !== runId) return null;
  const left = () => Promise.all([lookAt(path.join(home, "runs", runId)), lookAt(path.join(home, "deleting", runId))]);
  if (record.state === "not_finished") return { state: "not_finished", filesLeft: (await left()).includes("there") };
  if (record.state !== "deleted" || record.verified_absent !== true) return null;
  if ((await lookAt(path.join(home, "runs", runId))) !== "absent") return null;
  return { state: "deleted", rawUnconfirmed: isRecord(record.raw_file) && record.raw_file.verified_absent !== true };
}

export interface UnfinishedDelete {
  runId: string;
  run: DeletedRun;
}

/** Every delete that began and has not ended, so none is out of sight (fix round 1, item 26). */
export async function readUnfinishedDeletes(home: string): Promise<UnfinishedDelete[]> {
  let names: string[];
  try {
    names = await readdir(path.join(home, "deleted-runs"));
  } catch {
    return [];
  }
  const ids = names.filter((name) => name.endsWith(".json")).map((name) => name.slice(0, -5));
  const read = await mapWithLimit(ids.sort(), 16, async (runId) => ({ runId, run: await readDeletedRun(home, runId) }));
  return read.flatMap(({ runId, run }) => (run?.state === "not_finished" ? [{ runId, run }] : []));
}
