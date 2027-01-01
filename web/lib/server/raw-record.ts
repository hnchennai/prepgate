import "server-only";
import { createHash } from "node:crypto";
import { constants } from "node:fs";
import { lstat, open } from "node:fs/promises";
import path from "node:path";
import { isRunId } from "@/lib/run-id";
import { isRecord } from "@/lib/run-records";
import { rawRecordOf, type RawRecord } from "@/lib/raw-record";
import { readSmallJson } from "./run-store";

// The uploaded file's deletion record (slice 5b; 0b ADR rule 19): in the bundle's lineage when that
// log is intact, else in raw_deletion.json beside it.

/**
 * How much of the end of lineage.jsonl is read. Measured on 26 Dec 2026 after an Apply: the
 * 42-column demo tape writes 691,093 bytes (340 lines), a 1,000-column synthetic tape 15,090,186
 * bytes (7,454 lines), and the longest line is 2,458 bytes. In both the raw file's event starts
 * about 6.2 KB before the end: only the pack's two events come after it. 256 KB is about 100 lines,
 * and it costs the same on every tape.
 */
export const LINEAGE_TAIL_BYTES = 256 * 1024;

const GENESIS = "0".repeat(64);
const OWN_HASH = /"hash":"([0-9a-f]{64})",/;
const PREVIOUS = /"prev_hash":"([0-9a-f]{64})"/;

/**
 * The `raw_file` events of a piece of the log, oldest first, or null when that piece is not intact:
 * a line whose hash is not its own, a line that does not follow the one before it, or a torn last
 * line. `whole` says the piece starts at the start of the log; otherwise its first, cut line is
 * dropped. What comes before the piece is not checked here: `verify-lineage` checks a whole log.
 *
 * The engine writes each line as JSON with sorted keys and no white space, and hashes that text
 * without its `hash` key (lineage.py). So the hash is checked on the text itself.
 */
export function rawFileEvents(piece: Buffer, whole: boolean): unknown[] | null {
  const lines = piece.toString("utf8").split("\n");
  if (lines.pop() !== "") return null;
  if (!whole && lines.length > 1) lines.shift();
  let previous: string | null = whole ? GENESIS : null;
  const events: unknown[] = [];
  for (const line of lines) {
    const own = OWN_HASH.exec(line)?.[1];
    const before = PREVIOUS.exec(line)?.[1];
    if (own === undefined || before === undefined || (previous !== null && before !== previous)) return null;
    if (createHash("sha256").update(line.replace(OWN_HASH, "")).digest("hex") !== own) return null;
    previous = own;
    if (!line.includes('"step":"raw_file"')) continue;
    try {
      const event = JSON.parse(line) as unknown;
      if (isRecord(event) && event.step === "raw_file") events.push(event);
    } catch {
      return null;
    }
  }
  return events;
}

async function lineageEvents(bundle: string): Promise<unknown[]> {
  try {
    if (!(await lstat(bundle)).isDirectory()) return [];
    const handle = await open(path.join(bundle, "lineage.jsonl"), constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
    try {
      const info = await handle.stat();
      if (!info.isFile()) return [];
      const length = Math.min(info.size, LINEAGE_TAIL_BYTES);
      const buffer = Buffer.alloc(length);
      const { bytesRead } = await handle.read(buffer, 0, length, info.size - length);
      return bytesRead === length ? (rawFileEvents(buffer, length === info.size) ?? []) : [];
    } finally {
      await handle.close();
    }
  } catch {
    // Never pass on the error: its message can hold a path or quote the file.
    return [];
  }
}

/** What the engine recorded of the uploaded file, or null when no record can be read. */
export async function readRawRecord(home: string, runId: string): Promise<RawRecord | null> {
  if (!isRunId(runId)) return null;
  const dir = path.join(home, "runs", runId);
  const [events, beside] = await Promise.all([lineageEvents(path.join(dir, "bundle")), readSmallJson(path.join(dir, "raw_deletion.json"))]);
  return rawRecordOf(events, beside);
}
