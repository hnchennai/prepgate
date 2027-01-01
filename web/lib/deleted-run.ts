// What the runs list says after a run was deleted (slice 5b), from the engine's delete record
// (D73, deleted-runs/<run_id>.json). Fixed words and the short run id: the record holds no name.

import { shortRunId } from "@/lib/run-id";

export type DeletedRun =
  /** The record says the whole folder was checked gone. */
  | { state: "deleted"; /** The engine could not say the uploaded file itself is gone. */ rawUnconfirmed: boolean }
  /** The delete began and has not ended. The engine tries again. */
  | { state: "not_finished"; /** Some of the run was still on the disk when this was read. */ filesLeft: boolean };

export function deletedLine(runId: string, run: DeletedRun): string {
  const name = `Run ${shortRunId(runId)}`;
  if (run.state === "not_finished") {
    return run.filesLeft
      ? `${name} is not fully deleted. Some of its files are still on this computer. The engine tries again each minute while it is running.`
      : `The delete of run ${shortRunId(runId)} is not finished. The engine tries again each minute while it is running.`;
  }
  if (run.rawUnconfirmed) return `${name} was deleted, but the engine could not confirm that its uploaded file is gone. Another name for that file may be on this disk.`;
  return `${name} was deleted.`;
}
