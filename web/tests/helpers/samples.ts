import { createHash } from "node:crypto";
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { SAMPLES, type SampleWord } from "@/lib/samples";

/** A cell of the stand-in samples: it must never reach a page, a response or a record. */
export const SAMPLE_CELL = "SENTINELSAMPLECELL88";
export const SAMPLE_BYTES: Record<SampleWord, Buffer> = {
  nbfc: Buffer.from(`loan_id,converted_flag\nSYN0001,${SAMPLE_CELL}\n`),
  psb: Buffer.from(`PK\u0003\u0004 ${SAMPLE_CELL}`),
};
export const OUTCOMES = { nbfc: "converted_flag", psb: "CONVERTED_FLG" } as const;

/** Writes the two samples as `./prepgate` leaves them: small files, manifests in the generator's shape. */
export async function writeSamples(home: string, changes: Partial<Record<SampleWord, Record<string, unknown>>> = {}): Promise<string> {
  const dir = path.join(home, "samples");
  await mkdir(dir, { recursive: true });
  for (const word of ["nbfc", "psb"] as const) {
    const { file } = SAMPLES[word];
    const bytes = SAMPLE_BYTES[word];
    await writeFile(path.join(dir, file), bytes);
    const entry = {
      name: file,
      bytes: bytes.length,
      sha256: createHash("sha256").update(bytes).digest("hex"),
      as_of_date: "2026-10-31",
      outcome: { column: OUTCOMES[word], position: 2, meaning: "converted" },
      ...changes[word],
    };
    await writeFile(path.join(dir, file.replace(/\.[a-z]+$/, ".manifest.json")), JSON.stringify({ file: entry, side_files: [] }));
  }
  return dir;
}
