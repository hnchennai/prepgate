import { readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";

export const WEB = path.resolve(import.meta.dirname, "..", "..");
export const REPO = path.resolve(WEB, "..");
// Generated files (web/.gitignore) are not source.
const SKIP = new Set(["node_modules", ".next", "tests", "next-env.d.ts"]);
const CODE = /\.(ts|tsx|js|mjs|cjs|css|json|html|md)$/;

/** Every code and text file of the web app that ships or configures it (tests excluded). */
export function sourceFiles(root = WEB): string[] {
  const out: string[] = [];
  for (const name of readdirSync(root)) {
    if (SKIP.has(name)) continue;
    const full = path.join(root, name);
    if (statSync(full).isDirectory()) out.push(...sourceFiles(full));
    else if (CODE.test(name) && name !== "pnpm-lock.yaml") out.push(full);
  }
  return out;
}

export const read = (file: string) => readFileSync(file, "utf8");
export const rel = (file: string) => path.relative(WEB, file);
