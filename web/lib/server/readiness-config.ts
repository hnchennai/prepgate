import "server-only";
import { createHash } from "node:crypto";
import { readdir, readFile, stat } from "node:fs/promises";
import path from "node:path";
import { isConfigText } from "@/lib/readiness-view";

// Each gate's "what it needs" line (spec D69), from the readiness config beside web/
// (config/readiness/<use_case>.yaml, key `needs` on each gate). Read line by line, as
// lib/server/catalogue.ts reads the checks: a gate is `  - id: <token>` under the top-level
// `gates:` key, with a plain one-line `    needs: <text>`. Anything else is skipped, never shown
// half-read. The web holds no copy of the lines. scores.json does not carry them.
//
// A value is read as the engine's YAML loader reads a plain scalar: a ` #` starts a comment, and
// the text is then held to the engine's own rule (isConfigText, config.py `_TEXT`). A value the
// engine would refuse, or read as something other than text, is not shown.

const TOP_KEY = /^([A-Za-z_][A-Za-z0-9_]*):/;
const USE_CASE = /^use_case: ([a-z][a-z0-9_]{0,63})\s*$/;
const ID = /^ {2}- id: ([a-z][a-z0-9_]{0,63})\s*$/;
const NEEDS = /^ {4}needs: (.+)$/;
/** A plain scalar YAML would not read as text: a number, a boolean or a null (YAML 1.1, as PyYAML resolves them). */
const NOT_TEXT = /^(?:[-+]?[0-9][0-9_]*(?:\.[0-9_]*)?(?:[eE][-+]?[0-9]+)?|[-+]?\.[0-9_]+|yes|no|true|false|on|off|null|y|n)$/i;
const CONFIG_FILE = /^readiness\/[a-z][a-z0-9_]{0,63}\.yaml$/;
/** Any other list item under `gates:`: the gate it would belong to is not known, so the gate is reset. */
const OTHER_ITEM = /^ {2}- /;
/** A line deeper than a gate's keys: a value that went on past its first line. */
const DEEPER = /^ {5,}\S/;
/** A readiness config is a few KiB. A file over this is not read, so no card is matched to it. */
export const MAX_CONFIG_BYTES = 256 * 1024;

/** A `needs:` value as the engine reads it, or null when it would not be text the engine takes. */
export function needsValue(raw: string): string | null {
  // A quoted or block scalar, an alias or a tag, or a flow or sequence start, is not read.
  if (/^["'|>&*!%@`,[\]{}?#]|^- /.test(raw)) return null;
  const comment = raw.search(/\s#/);
  const value = (comment === -1 ? raw : raw.slice(0, comment)).trim();
  if (NOT_TEXT.test(value)) return null;
  return isConfigText(value) ? value : null;
}

export interface ReadinessNeeds {
  useCase: string | null;
  /** Gate id to its needs line, in the file's order. */
  needs: Map<string, string>;
}

export function parseNeeds(text: string): ReadinessNeeds {
  let useCase: string | null = null;
  const needs = new Map<string, string>();
  let inGates = false;
  let gate: string | null = null;
  // The gate whose needs line was the last key read: a deeper line after it means the value goes on.
  let lastNeeds: string | null = null;
  for (const line of text.split("\n")) {
    if (lastNeeds !== null && DEEPER.test(line) && !/^\s*#/.test(line)) {
      // A value on more than one line is not one plain line: nothing is shown for that gate.
      needs.delete(lastNeeds);
      continue;
    }
    if (line.trim() !== "" && !/^\s*#/.test(line)) lastNeeds = null;
    const top = TOP_KEY.exec(line);
    if (top) {
      inGates = top[1] === "gates";
      gate = null;
      const uc = USE_CASE.exec(line);
      if (uc) useCase = uc[1]!;
      continue;
    }
    if (!inGates) continue;
    const id = ID.exec(line);
    if (id) {
      gate = id[1]!;
      continue;
    }
    if (OTHER_ITEM.test(line)) {
      gate = null;
      continue;
    }
    const m = NEEDS.exec(line);
    if (gate && m) {
      const value = needsValue(m[1]!);
      if (value !== null) needs.set(gate, value);
      lastNeeds = gate;
    }
  }
  return { useCase, needs };
}

/** Use case id to its gates' needs lines. Empty when the folder cannot be read. */
export async function readNeeds(webDir: string = process.cwd()): Promise<Map<string, Map<string, string>>> {
  const dir = path.join(webDir, "..", "config", "readiness");
  const out = new Map<string, Map<string, string>>();
  try {
    const names = (await readdir(dir, { withFileTypes: true })).filter((e) => e.isFile() && e.name.endsWith(".yaml")).map((e) => e.name);
    for (const name of names.sort()) {
      const parsed = parseNeeds(await readFile(path.join(dir, name), "utf8"));
      if (parsed.useCase !== null && `${parsed.useCase}.yaml` === name) out.set(parsed.useCase, parsed.needs);
    }
  } catch {
    return new Map();
  }
  return out;
}

export interface ConfigNeeds {
  /** SHA-256 of the bytes read, as the engine hashes the config it scored with. */
  sha256: string;
  needs: Map<string, string>;
}

/**
 * One readiness config's needs lines and the hash of the bytes they were read from, by the file
 * name scores.json gives (`readiness/<use_case>.yaml`). Kept per file by its modified time and
 * size, so a file changed while the server runs is read again. Null when it cannot be read.
 */
const byFile = new Map<string, { mtimeMs: number; size: number; read: ConfigNeeds }>();
export async function readNeedsFor(webDir: string, file: string): Promise<ConfigNeeds | null> {
  if (!CONFIG_FILE.test(file)) return null;
  const full = path.join(webDir, "..", "config", file);
  try {
    const { mtimeMs, size } = await stat(full);
    if (size > MAX_CONFIG_BYTES) return null;
    const kept = byFile.get(full);
    if (kept && kept.mtimeMs === mtimeMs && kept.size === size) return kept.read;
    const bytes = await readFile(full);
    const parsed = parseNeeds(bytes.toString("utf8"));
    if (parsed.useCase === null || `readiness/${parsed.useCase}.yaml` !== file) return null;
    const read = { sha256: createHash("sha256").update(bytes).digest("hex"), needs: parsed.needs };
    byFile.set(full, { mtimeMs, size, read });
    return read;
  } catch {
    return null;
  }
}
