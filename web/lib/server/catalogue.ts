import "server-only";
import { readFile } from "node:fs/promises";
import path from "node:path";

// The checks page's words for each check, from the check catalogue (config/checks/checks.yaml):
// `why`, why it matters (D49), `measures`, what it counts, and `name`. Read line by line: every entry
// is a plain one-line scalar (tests/unit/catalogue.test.ts holds the file to that). Anything
// else is skipped.

export interface CatalogueEntry {
  /** The check's short name (slice 4b: the readiness cards name each check that lost points). */
  name?: string;
  measures?: string;
  why?: string;
}

const ID = /^ {2}- id: ([A-Z]{2,5}-\d{3})\s*$/;
const KEY = /^ {4}(measures|why|name): (.+)$/;
const HIDDEN = /[\p{Cc}\p{Cf}\p{Cs}]/u;

export function parseCatalogue(text: string): Map<string, CatalogueEntry> {
  const entries = new Map<string, CatalogueEntry>();
  let current: CatalogueEntry | null = null;
  for (const line of text.split("\n")) {
    const id = ID.exec(line);
    if (id) {
      current = {};
      entries.set(id[1]!, current);
      continue;
    }
    const m = KEY.exec(line);
    if (current && m) {
      const value = m[2]!.trim();
      // A quoted or block scalar is not read here: it is skipped, never shown half-read.
      if (!/^["'|>]/.test(value) && value.length <= 400 && !HIDDEN.test(value)) current[m[1] as keyof CatalogueEntry] = value;
    }
  }
  return entries;
}

/** The catalogue beside web/: <repo>/config/checks/checks.yaml. Empty when it cannot be read. */
export async function readCatalogue(webDir: string = process.cwd()): Promise<Map<string, CatalogueEntry>> {
  try {
    return parseCatalogue(await readFile(path.join(webDir, "..", "config", "checks", "checks.yaml"), "utf8"));
  } catch {
    return new Map();
  }
}
