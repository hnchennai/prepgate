import { describe, expect, it } from "vitest";
import { checkStatus, leftOutWords, orderFindings, reasonWords, resultWords, typeWords, withheldWords } from "@/lib/bundle-words";
import { parseFindings } from "@/lib/inspect-view";
import { bannedWordsIn } from "../helpers/banned";
import { FINDINGS } from "../helpers/bundle";

// Criteria 3 and 4: plain words for the profile and checks pages (AC 5, D29, DESIGN.md section 12).

const findings = parseFindings(FINDINGS)!.findings;
const byId = (id: string) => findings.find((f) => f.checkId === id)!;

describe("check results in words", () => {
  it("says what was counted, of how many", () => {
    expect(resultWords(byId("EXD-001"))).toBe("30 of 2,001 cells");
    expect(resultWords(byId("VAL-003"))).toBe("None of 2,001 cells");
    expect(resultWords(byId("STR-001"))).toBe("1 of 5 columns");
    expect(resultWords(byId("PII-001"))).toBe("Not counted");
  });

  it("gives each finding a status with a word, never colour alone", () => {
    // D52: EXD-001 (98.5% pass) and STR-004 (99.95%) found something at 98% or more: Minor.
    expect(findings.map(checkStatus)).toEqual(["warning", "minor", "passed", "not_evaluable", "not_run", "minor"]);
  });

  it("puts what found something first, by consequence, and what passed last", () => {
    expect(orderFindings(findings).map((f) => f.checkId)).toEqual(["STR-001", "EXD-001", "STR-004", "UNQ-001", "PII-001", "VAL-003"]);
  });

  it("says why a check did not run, and never echoes an unknown reason", () => {
    expect(reasonWords("not_built")).toBe("This check is not built yet. It comes with masking.");
    expect(reasonWords("toString")).toBe("The engine gave no further reason.");
    expect(reasonWords(null)).toBeNull();
  });
});

describe("total rows left out (D29)", () => {
  it("states the count and the rows", () => {
    expect(leftOutWords({ count: 1, rows: [2002] })).toBe("1 total row was left out of row counts: row 2,002. The profile still counts it.");
    expect(leftOutWords({ count: 0, rows: [] })).toBe("No total rows were found, so no rows were left out of row counts.");
    expect(leftOutWords({ count: 12, rows: Array.from({ length: 12 }, (_, i) => 1000 + i) })).toBe(
      "12 total rows were left out of row counts: rows 1,000, 1,001, 1,002, 1,003, 1,004, 1,005, 1,006, 1,007, 1,008, 1,009, and 2 more. The profile still counts them.",
    );
    expect(leftOutWords(null)).toContain("could not be read");
  });
});

describe("profile words", () => {
  it("names types and withheld statistics, never echoing an unknown token", () => {
    expect(typeWords("decimal")).toBe("Decimal");
    expect(typeWords("constructor")).toBe("Other");
    expect(withheldWords("withheld_free_text")).toBe("Withheld: free text");
    expect(withheldWords("withheld_new_reason")).toBe("Withheld");
  });

  it("uses no banned word in any sentence (AC 21)", () => {
    const all = [leftOutWords({ count: 3, rows: [1, 2, 3] }), ...["not_built", "role_not_mapped", "withheld_not_cleared"].map((r) => reasonWords(r))].join(" ");
    expect(bannedWordsIn(all)).toEqual([]);
  });
});
