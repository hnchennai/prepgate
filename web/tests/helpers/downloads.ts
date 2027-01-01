import { createHash } from "node:crypto";
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";

/** Synthetic export files, and a manifest.json in the engine's shape (`files` by name: sha256, size). */
export const PACK_BYTES = "%PDF-1.7 synthetic pack\n";
export const MASKED_BYTES = "loan_id,name\nSYN0001,tok_a1b2\n";

export const sha256Of = (data: string | Buffer) => createHash("sha256").update(data).digest("hex");

export async function writeExports(runDir: string, files: Record<string, string | Buffer> = { "evidence_pack.pdf": PACK_BYTES, "masked.csv": MASKED_BYTES }) {
  const bundle = path.join(runDir, "bundle");
  await mkdir(bundle, { recursive: true });
  const listed: Record<string, { sha256: string; size: number }> = {};
  for (const [name, data] of Object.entries(files)) {
    await writeFile(path.join(bundle, name), data);
    listed[name] = { sha256: sha256Of(data), size: Buffer.byteLength(data) };
  }
  await writeFile(path.join(bundle, "manifest.json"), JSON.stringify({ engine_version: "0.1.0", files: listed, lineage_event_count: 3 }));
}
