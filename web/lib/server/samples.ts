import "server-only";
import { createHash } from "node:crypto";
import { constants } from "node:fs";
import { lstat, open } from "node:fs/promises";
import path from "node:path";
import { isIsoDate } from "@/lib/format";
import { isRecord } from "@/lib/run-records";
import { SAMPLES, type Sample, type SampleWord } from "@/lib/samples";
import { MAX_OUTCOME_COLUMN_CHARS, MAX_UPLOAD_BYTES, OUTCOME_MEANINGS } from "@/lib/upload-rules";
import { readSmallJson } from "./run-store";

// The two sample files `./prepgate` makes in <home>/samples (slice 6, D75). Read only: an upload
// takes a copy into its own run, and the sample stays. A link is not followed anywhere here.

const folderOf = (home: string) => path.join(/*turbopackIgnore: true*/ home, "samples");
const manifestName = (word: SampleWord) => SAMPLES[word].file.replace(/\.[a-z]+$/, ".manifest.json");
const MAX_MANIFEST_BYTES = 4 * 1024 * 1024;

interface Known extends Sample {
  sha256: string;
}

async function isRealFolder(folder: string): Promise<boolean> {
  try {
    return (await lstat(folder)).isDirectory();
  } catch {
    return false;
  }
}

/** What the generator's manifest says of the sample, or null when it does not say all of it. */
async function known(home: string, word: SampleWord): Promise<Known | null> {
  const folder = folderOf(home);
  if (!(await isRealFolder(folder))) return null;
  const manifest = await readSmallJson(path.join(folder, manifestName(word)), MAX_MANIFEST_BYTES);
  const file = isRecord(manifest) ? manifest.file : null;
  if (!isRecord(file) || file.name !== SAMPLES[word].file || !isRecord(file.outcome)) return null;
  const { bytes, sha256, as_of_date: asOf } = file;
  const { column, meaning } = file.outcome;
  const outcomeMeaning = OUTCOME_MEANINGS.find((m) => m.id === meaning)?.id;
  if (typeof bytes !== "number" || !Number.isSafeInteger(bytes) || bytes < 1 || bytes > MAX_UPLOAD_BYTES) return null;
  if (typeof sha256 !== "string" || typeof asOf !== "string" || !isIsoDate(asOf)) return null;
  if (typeof column !== "string" || column === "" || column.length > MAX_OUTCOME_COLUMN_CHARS || !outcomeMeaning) return null;
  return { word, size: bytes, asOf, outcomeColumn: column, outcomeMeaning, sha256 };
}

/** The samples the upload page can offer: those whose manifest reads well and whose file is there. */
export async function readSamples(home: string): Promise<Sample[]> {
  const found = await Promise.all(
    (Object.keys(SAMPLES) as SampleWord[]).map(async (word): Promise<Sample | null> => {
      const sample = await known(home, word);
      if (sample === null) return null;
      try {
        const info = await lstat(path.join(folderOf(home), SAMPLES[word].file));
        if (!info.isFile() || info.size !== sample.size) return null;
      } catch {
        return null;
      }
      const { size, asOf, outcomeColumn, outcomeMeaning } = sample;
      return { word, size, asOf, outcomeColumn, outcomeMeaning };
    }),
  );
  return found.filter((sample) => sample !== null);
}

/** The sample's bytes, held to its manifest. Null when it is missing, a link, or not those bytes. */
export async function readSampleBytes(home: string, word: SampleWord): Promise<Uint8Array | null> {
  const sample = await known(home, word);
  if (sample === null) return null;
  try {
    // O_NONBLOCK: opening a named pipe put in its place must not wait for a writer.
    const handle = await open(path.join(folderOf(home), SAMPLES[word].file), constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK);
    try {
      const info = await handle.stat();
      // The size is known before a byte is read, so no more than the cap is ever held.
      if (!info.isFile() || info.size !== sample.size) return null;
      const bytes = await handle.readFile();
      return bytes.length === sample.size && createHash("sha256").update(bytes).digest("hex") === sample.sha256 ? bytes : null;
    } finally {
      await handle.close();
    }
  } catch {
    return null;
  }
}
