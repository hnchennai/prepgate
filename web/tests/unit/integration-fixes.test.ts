import path from "node:path";
import { describe, expect, it } from "vitest";
import { checkStatus, orderFindings, resultWords } from "@/lib/bundle-words";
import { formatFileSize } from "@/lib/format";
import type { Finding } from "@/lib/inspect-view";
import { readCatalogue } from "@/lib/server/catalogue";
import { read, REPO, WEB } from "../helpers/source";

// Slice 2b-2 integration fixes: five things that looked wrong on
// screen when the web ran against the real engine.

const base: Finding = {
  checkId: "VAL-001",
  name: "Type conformance",
  columns: ["Disbursed Amt"],
  count: 0,
  denominator: 10_000,
  passShare: 1,
  status: "ok",
  unit: "cell",
  severity: "warning",
  reason: null,
};

/** Each check's param names, read from the catalogue text: `params: {a: 1}` or a block under it. */
function paramNames(text: string): Map<string, string[]> {
  const out = new Map<string, string[]>();
  let id: string | null = null;
  let inParams = false;
  for (const line of text.split("\n")) {
    const idLine = /^ {2}- id: (\S+)$/.exec(line);
    if (idLine) {
      id = idLine[1]!;
      out.set(id, []);
      inParams = false;
      continue;
    }
    if (id === null) continue;
    const inline = /^ {4}params: \{(.*)\}\s*(#.*)?$/.exec(line);
    if (inline) {
      for (const m of inline[1]!.matchAll(/([A-Za-z_][A-Za-z0-9_]*)\s*:/g)) out.get(id)!.push(m[1]!);
      inParams = false;
      continue;
    }
    if (/^ {4}params:\s*(#.*)?$/.test(line)) {
      inParams = true;
      continue;
    }
    if (inParams) {
      const key = /^ {6}([A-Za-z_][A-Za-z0-9_]*)\s*:/.exec(line);
      if (key) out.get(id)!.push(key[1]!);
      else if (/^ {0,4}\S/.test(line)) inParams = false;
    }
  }
  return out;
}

describe("I1: no config key shows on screen", () => {
  it("no measures or why line holds a snake_case token or one of its check's param names", async () => {
    const text = read(path.join(REPO, "config", "checks", "checks.yaml"));
    const params = paramNames(text);
    const catalogue = await readCatalogue(WEB);
    expect(params.size).toBe(42);
    // The reader is real: it finds the params this test exists for.
    expect(params.get("EXD-003")).toEqual(["significant_digits", "length_16_min_share"]);
    const found: string[] = [];
    for (const [id, names] of params) {
      const entry = catalogue.get(id)!;
      for (const [key, line] of [["measures", entry.measures], ["why", entry.why]] as const) {
        expect(line, `${id} ${key}`).toBeTruthy();
        for (const token of line!.match(/\b[A-Za-z0-9]+_[A-Za-z0-9_]+\b/g) ?? []) found.push(`${id} ${key}: ${token}`);
        for (const name of names) if (new RegExp(`\\b${name}\\b`).test(line!)) found.push(`${id} ${key}: ${name}`);
      }
    }
    expect(found).toEqual([]);
  });

  it("EXD-003 says what it counts in plain words", async () => {
    const measures = (await readCatalogue(WEB)).get("EXD-003")!.measures!;
    expect(measures).toContain("at least a set share of the column's 16-digit cells end in zero");
  });
});

describe("I2: TIM-003 counts months, not columns", () => {
  const tim = (count: number, denominator: number): Finding => ({ ...base, checkId: "TIM-003", name: "Gaps in monthly coverage", unit: "column", count, denominator });

  it("says months", () => {
    expect(resultWords(tim(0, 54))).toBe("None of 54 months");
    expect(resultWords(tim(3, 54))).toBe("3 of 54 months");
    expect(resultWords(tim(1, 1))).toBe("1 of 1 month");
  });

  it("the catalogue agrees: TIM-003 counts months in the window", async () => {
    expect((await readCatalogue(WEB)).get("TIM-003")!.measures).toContain("Count is the number of empty months in the window.");
  });

  it("other column checks still say columns", () => {
    expect(resultWords({ ...base, checkId: "STR-001", unit: "column", count: 1, denominator: 5 })).toBe("1 of 5 columns");
  });
});

describe("I3: a denominator of 0 is not counted", () => {
  it("shows Not counted for 0 of 0, as for a null count", () => {
    expect(resultWords({ ...base, count: 0, denominator: 0, passShare: null, status: "not_evaluable" })).toBe("Not counted");
    expect(resultWords({ ...base, count: null, denominator: null, passShare: null, status: "not_evaluable" })).toBe("Not counted");
    expect(resultWords({ ...base, count: 0, denominator: 0, passShare: null })).toBe("Not counted");
  });
});

describe("I4: inside Found something, Warning before Minor, then by count, largest first", () => {
  it("ignores severity, and ties keep catalogue order", () => {
    const f = (checkId: string, count: number, passShare: number, severity: Finding["severity"]): Finding => ({ ...base, checkId, count, passShare, severity });
    const findings = [
      f("A-001", 5, 0.5, "gate_candidate"),
      f("A-002", 40, 0.6, "info"),
      f("A-003", 40, 0.7, "warning"),
      f("A-004", 3, 0.99, "gate_candidate"),
      f("A-005", 90, 0.99, "info"),
    ];
    expect(findings.map(checkStatus)).toEqual(["warning", "warning", "warning", "minor", "minor"]);
    expect(orderFindings(findings).map((x) => x.checkId)).toEqual(["A-002", "A-003", "A-001", "A-005", "A-004"]);
  });
});

describe("I5: a file size rounds to the nearest unit, and under 1 KB shows bytes", () => {
  it.each([
    [1, "1 byte"],
    [512, "512 bytes"],
    [1023, "1,023 bytes"],
    [1024, "1 KB"],
    [1535, "1 KB"],
    [1536, "2 KB"],
    [6331, "6 KB"],
    [1024 * 1024 - 1, "1.0 MB"],
    [5 * 1024 * 1024 + 300_000, "5.3 MB"],
    [50 * 1024 * 1024, "50.0 MB"],
  ])("%i bytes reads %s", (bytes, words) => {
    expect(formatFileSize(bytes)).toBe(words);
  });
});
