import "server-only";
import { readFile } from "node:fs/promises";
import path from "node:path";

// The role picker's roles (slice 3b-2, criterion 5), from the column role dictionary
// (config/dictionary/loan_tape.yaml): each role's `id`, `label` and `multiple` flag (D66: a role
// with `multiple: false` may be held by one column only), in the file's order. Read
// line by line, as lib/server/catalogue.ts reads the checks: an entry is `  - id: <token>` with a
// plain one-line `    label: <text>`. Anything else is skipped, never shown half-read. The web
// holds no copy of the list.

export interface Role {
  id: string;
  label: string;
  /** May more than one column hold it. A flag that cannot be read is false: bulk confirm then asks. */
  multiple: boolean;
}

const SECTION = /^roles:\s*$/;
const TOP_KEY = /^[A-Za-z_]/;
const ID = /^ {2}- id: ([a-z][a-z0-9_]{0,39})\s*$/;
const LABEL = /^ {4}label: (.+)$/;
const MULTIPLE = /^ {4}multiple: (true|false)\s*(#.*)?$/;
const HIDDEN = /[\p{Cc}\p{Cf}\p{Cs}]/u;

export function parseRoles(text: string): Role[] {
  const roles: Role[] = [];
  let inRoles = false;
  let current: { id: string; label?: string; multiple: boolean } | null = null;
  const finish = () => {
    if (current?.label !== undefined) roles.push({ id: current.id, label: current.label, multiple: current.multiple });
    current = null;
  };
  for (const line of text.split("\n")) {
    if (SECTION.test(line)) {
      inRoles = true;
      continue;
    }
    if (TOP_KEY.test(line)) {
      finish();
      inRoles = false;
      continue;
    }
    if (!inRoles) continue;
    const id = ID.exec(line);
    if (id) {
      finish();
      current = { id: id[1]!, multiple: false };
      continue;
    }
    const multiple = MULTIPLE.exec(line);
    if (current && multiple) {
      current.multiple = multiple[1] === "true";
      continue;
    }
    const label = LABEL.exec(line);
    if (current && label) {
      const value = label[1]!.replace(/\s+#.*$/, "").trim();
      // A quoted or block scalar is not read here.
      if (value !== "" && !/^["'|>&*!]/.test(value) && value.length <= 80 && !HIDDEN.test(value)) current.label = value;
    }
  }
  finish();
  return roles;
}

/** The dictionary beside web/: <repo>/config/dictionary/loan_tape.yaml. Empty when it cannot be read. */
export async function readRoles(webDir: string = process.cwd()): Promise<Role[]> {
  try {
    return parseRoles(await readFile(path.join(webDir, "..", "config", "dictionary", "loan_tape.yaml"), "utf8"));
  } catch {
    return [];
  }
}

/** The roles a column's picker offers: every role but the outcome, which only the outcome named at upload holds. */
export const reviewRoles = (roles: readonly Role[]) => roles.filter((r) => r.id !== "outcome");

/** D66: the role ids one column only may hold, as the dictionary says. */
export const onceOnlyRoles = (roles: readonly Role[]): string[] => roles.filter((r) => !r.multiple).map((r) => r.id);
