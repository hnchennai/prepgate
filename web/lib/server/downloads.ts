import "server-only";
import { createHash } from "node:crypto";
import { constants } from "node:fs";
import { lstat, open, type FileHandle } from "node:fs/promises";
import path from "node:path";
import type { Downloads, DownloadWord } from "@/lib/downloads";
import { isRecord } from "@/lib/run-records";
import { readRunState, readSmallJson } from "./run-store";

// The masked file and the evidence pack, served from the run folder (slice 5b, D72). Read only.

const FILES = {
  "evidence_pack.pdf": { type: "application/pdf", saveAs: "prepgate-evidence-pack", extension: "pdf" },
  "masked.csv": { type: "text/csv; charset=utf-8", saveAs: "prepgate-masked-file", extension: "csv" },
  "masked.xlsx": { type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", saveAs: "prepgate-masked-file", extension: "xlsx" },
} as const;
type FileName = keyof typeof FILES;

// Apply writes one masked file: masked.csv for a CSV, masked.xlsx for a workbook.
const NAMES: Record<DownloadWord, readonly FileName[]> = { pack: ["evidence_pack.pdf"], masked: ["masked.csv", "masked.xlsx"] };

/** The comment keeps the build from tracing the whole project: the folder is known only at run time. */
const fileIn = (bundle: string, name: FileName) => path.join(/*turbopackIgnore: true*/ bundle, name);

const CHUNK_BYTES = 256 * 1024;
const SHA256 = /^[0-9a-f]{64}$/;

/** The size of a regular file, or null for anything else. A link is not followed. */
async function regularSize(file: string): Promise<number | null> {
  try {
    const info = await lstat(file);
    return info.isFile() ? info.size : null;
  } catch {
    return null;
  }
}

/** The bundle folder of a run whose last job is a done Apply, or null. The one gate of a download. */
async function appliedBundle(home: string, runId: string): Promise<string | null> {
  const read = await readRunState(home, runId);
  if (read.kind !== "found" || read.state.job?.job !== "apply" || read.state.job.state !== "done") return null;
  const bundle = path.join(home, "runs", runId, "bundle");
  try {
    return (await lstat(bundle)).isDirectory() ? bundle : null;
  } catch {
    return null;
  }
}

/** What the run page's buttons say. Not checked against the manifest: the route does that. */
export async function readDownloads(home: string, runId: string): Promise<Downloads> {
  const bundle = await appliedBundle(home, runId);
  if (bundle === null) return { pack: null, masked: null };
  const [pack, csv, xlsx] = await Promise.all((["evidence_pack.pdf", "masked.csv", "masked.xlsx"] as const).map((name) => regularSize(fileIn(bundle, name))));
  return {
    pack: pack ?? null,
    masked: csv != null ? { format: "CSV", size: csv } : xlsx != null ? { format: "XLSX", size: xlsx } : null,
  };
}

/** What manifest.json records of one file, or null when it does not say in the shape expected. */
async function recorded(bundle: string, name: FileName): Promise<{ sha256: string; size: number } | null> {
  const manifest = await readSmallJson(path.join(bundle, "manifest.json"));
  const files = isRecord(manifest) ? manifest.files : null;
  const entry = isRecord(files) && Object.hasOwn(files, name) ? files[name] : null;
  if (!isRecord(entry) || typeof entry.sha256 !== "string" || !SHA256.test(entry.sha256)) return null;
  if (typeof entry.size !== "number" || !Number.isSafeInteger(entry.size) || entry.size < 0) return null;
  return { sha256: entry.sha256, size: entry.size };
}

/** Opens a regular file by its own name, a link refused. Null when there is none. */
async function openRegular(file: string): Promise<FileHandle | null> {
  let handle: FileHandle;
  try {
    // O_NONBLOCK: opening a named pipe put in its place must not wait for a writer.
    handle = await open(file, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
  } catch {
    return null;
  }
  if ((await handle.stat()).isFile()) return handle;
  await handle.close();
  return null;
}

async function hashOf(handle: FileHandle, size: number): Promise<string> {
  const hash = createHash("sha256");
  const buffer = Buffer.allocUnsafe(CHUNK_BYTES);
  for (let at = 0; at < size; ) {
    const { bytesRead } = await handle.read(buffer, 0, Math.min(buffer.length, size - at), at);
    if (bytesRead === 0) break;
    hash.update(buffer.subarray(0, bytesRead));
    at += bytesRead;
  }
  return hash.digest("hex");
}

/**
 * The first `size` bytes of an open file, a piece at a time as they are asked for, then closed. They
 * are hashed again on their way out, and the last piece is sent only when all of them are the bytes
 * that were checked: a file edited in place meanwhile is a broken download, never a whole one.
 */
function streamOf(handle: FileHandle, size: number, sha256: string, close: () => Promise<void>): ReadableStream<Uint8Array> {
  let at = 0;
  const sent = createHash("sha256");
  return new ReadableStream<Uint8Array>(
    {
      async pull(controller) {
        try {
          if (at < size) {
            const buffer = Buffer.allocUnsafeSlow(Math.min(CHUNK_BYTES, size - at));
            const { bytesRead } = await handle.read(buffer, 0, buffer.length, at);
            // Cut short since it was checked: the browser sees a broken download, not a short file.
            if (bytesRead === 0) throw new Error("cut short");
            at += bytesRead;
            const piece = buffer.subarray(0, bytesRead);
            sent.update(piece);
            if (at === size && sent.digest("hex") !== sha256) throw new Error("changed since it was checked");
            controller.enqueue(piece);
          }
          if (at < size) return;
          await close();
          controller.close();
        } catch {
          await close();
          controller.error(new Error("The file could not be read to its end."));
        }
      },
      cancel: close,
    },
    { highWaterMark: 0 },
  );
}

export type OpenedDownload =
  | { kind: "ok"; type: string; extension: string; saveAs: string; body: () => ReadableStream<Uint8Array>; /** May be called more than once. */ close: () => Promise<void> }
  | { kind: "missing" }
  | { kind: "not_matching" };

/**
 * One of the two files, open and checked. Its bytes are hashed from the open file and must be the
 * ones manifest.json records. `body` then sends from that same open file, so another file put
 * under the name meanwhile is never what is sent.
 */
export async function openDownload(home: string, runId: string, word: DownloadWord): Promise<OpenedDownload> {
  const bundle = await appliedBundle(home, runId);
  if (bundle === null) return { kind: "missing" };
  for (const name of NAMES[word]) {
    const handle = await openRegular(fileIn(bundle, name));
    if (handle === null) continue;
    let matches = false;
    try {
      const expected = await recorded(bundle, name);
      const { size } = await handle.stat();
      matches = expected !== null && size === expected.size && (await hashOf(handle, size)) === expected.sha256;
      if (expected !== null && matches) {
        let closing: Promise<void> | null = null;
        const close = () => (closing ??= handle.close().catch(() => undefined));
        return { kind: "ok", ...FILES[name], body: () => streamOf(handle, size, expected.sha256, close), close };
      }
    } catch {
      // A read that failed. Its message is not passed on: it can hold a path.
    } finally {
      if (!matches) await handle.close();
    }
    return { kind: "not_matching" };
  }
  return { kind: "missing" };
}
