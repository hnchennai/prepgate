import { describe, expect, it } from "vitest";
import { parseColumnsPii, parseFindings, parseProfile, summarise } from "@/lib/inspect-view";
import { COLUMNS, FINDINGS, PROFILE, SENTINELS } from "../helpers/bundle";

// Criteria 2 to 4: what the pages read from the bundle. AC 4, D21, D26, D29.

const pii = parseColumnsPii(COLUMNS);
const profile = parseProfile(PROFILE, pii);
const findings = parseFindings(FINDINGS);

describe("parseProfile (AC 4, D21, D26)", () => {
  it("gives one row per column, in file order, with the engine's own names", () => {
    expect(profile?.rows.map((r) => r.name)).toEqual(["column_001", "PAN", "Disbursed Amt", "Sanction Date", "Date of Birth"]);
    expect(profile?.rows[0]?.headerShown).toBe(false);
  });

  it("keeps what the engine wrote and marks what it withheld", () => {
    const pan = profile!.rows[1]!;
    expect(pan).toMatchObject({ type: "code", missingRate: 0.01999, distinct: null, length: { withheld: "withheld_few_distinct_values" } });
    expect(pan.pii).toEqual({ pii: "pan", label: "PAN", direct: true });
    expect(profile!.rows[2]!.shapes).toEqual({ withheld: "withheld_free_text" });
  });

  it("gives percentiles for a cleared column only: numbers and months", () => {
    expect(profile!.rows[2]!.percentiles).toEqual({ kind: "numbers", values: { p05: 27000, p25: 61000, p50: 160000, p75: 520000, p95: 1500000 } });
    expect(profile!.rows[3]!.percentiles).toMatchObject({ kind: "months", values: { p05: "2023-12" } });
  });

  it("gives no percentiles for a value-free column, even one carrying values", () => {
    expect(profile!.rows[0]!.percentiles).toBeNull();
  });

  it("gives no percentiles to a column PII detection tagged, whatever the profile tier says (D21)", () => {
    expect(profile!.rows[4]!.percentiles).toBeNull();
    expect(profile!.rows[4]!.pii).toEqual({ pii: "quasi_dob", label: "Date of birth", direct: false });
  });

  it("gives no percentiles at all when columns.json cannot be read: it fails closed", () => {
    expect(parseProfile(PROFILE, null)!.rows.every((r) => r.percentiles === null)).toBe(true);
  });

  it("never carries a cell value, a top value or a withheld statistic", () => {
    const text = JSON.stringify([profile, pii]);
    for (const sentinel of SENTINELS) expect(text).not.toContain(sentinel);
  });

  it("refuses a file that is not a profile", () => {
    expect(parseProfile({}, pii)).toBeNull();
    expect(parseProfile({ columns: [{ position: 1, name: "a​b" }] }, pii)).toBeNull();
  });
});

describe("parseColumnsPii", () => {
  it("tags a class the web has no words for as PII, never as untagged", () => {
    const tagged = parseColumnsPii({ x: { position: 1, pii_class: "voter_id", pii_cleared: false } });
    expect(tagged?.get(1)?.tag).toEqual({ pii: "voter_id", label: "PII", direct: false });
  });

  it("does not count a column as cleared when it also carries a class", () => {
    expect(parseColumnsPii({ x: { position: 1, pii_class: "pan", pii_cleared: true } })?.get(1)?.cleared).toBe(false);
  });
});

describe("parseFindings (AC 5, D29)", () => {
  it("reads every finding with id, name, columns, count, pass share and status", () => {
    expect(findings?.findings).toHaveLength(6);
    expect(findings?.findings[1]).toEqual({
      checkId: "EXD-001",
      name: "Excel scientific notation",
      columns: ["PAN"],
      // Slice 4b: the first column's position, for the checks page's row anchor. This file has none.
      position: null,
      count: 30,
      denominator: 2001,
      passShare: 0.985007,
      status: "ok",
      unit: "cell",
      severity: "gate_candidate",
      reason: null,
    });
    expect(findings?.findings[4]).toMatchObject({ status: "not_run", reason: "not_built", count: null, passShare: null });
  });

  it("reads the total rows left out, with their row numbers (D29)", () => {
    expect(findings?.leftOut).toEqual({ count: 1, rows: [2002] });
    expect(findings?.dataRows).toBe(2001);
  });

  it("refuses a finding with a bad check id", () => {
    expect(parseFindings({ findings: [{ ...FINDINGS.findings[0], check_id: "<b>" }] })).toBeNull();
  });
});

describe("summarise (D46)", () => {
  it("counts columns profiled, columns tagged with a direct identifier, and checks that found something", () => {
    expect(summarise(profile, pii, findings)).toEqual({ columnsProfiled: 5, columnsTaggedPii: 1, checksWithFindings: 3 });
  });

  it("says nothing it cannot read", () => {
    expect(summarise(null, null, null)).toEqual({ columnsProfiled: null, columnsTaggedPii: null, checksWithFindings: null });
  });
});

// Slice 3b-2.
import { parseColumnNames, withReviewCleared } from "@/lib/inspect-view";
import { REVIEW_COLUMNS_JSON } from "../helpers/review";

describe("parseColumnNames: names joined by position (criterion 2)", () => {
  it("gives each position the name columns.json keys it by, and Apply's protected flag", () => {
    const names = parseColumnNames({ ...REVIEW_COLUMNS_JSON, converted_flag: { position: 7, protected: true } });
    expect(names?.get(2)).toEqual({ name: "PAN", protected: false });
    expect(names?.get(7)).toEqual({ name: "converted_flag", protected: true });
    expect(names?.size).toBe(7);
  });

  it.each([
    ["not an object", []],
    ["an entry with no position", { a: { pii_class: null } }],
    ["two names on one position", { a: { position: 1 }, b: { position: 1 } }],
  ])("is null for %s", (_label, raw) => {
    expect(parseColumnNames(raw)).toBeNull();
  });

  it("leaves out a name it will not show: too long or with a hidden character", () => {
    const names = parseColumnNames({ ["x".repeat(300)]: { position: 1 }, "a\u200bb": { position: 2 }, ok: { position: 3 } });
    expect([...names!.keys()]).toEqual([3]);
  });
});

describe("withReviewCleared: value statistics follow the review (criterion 13, D58)", () => {
  it("keeps percentiles only for a column the review shows as cleared", () => {
    const gated = withReviewCleared(profile!, new Map([[3, false], [4, true]]));
    expect(gated.rows[2]!.percentiles).toBeNull();
    expect(gated.rows[3]!.percentiles).toMatchObject({ kind: "months" });
  });

  it("hides them for a column the review does not list", () => {
    expect(withReviewCleared(profile!, new Map([[3, true]])).rows[3]!.percentiles).toBeNull();
  });

  it("fails closed: no review, no percentiles at all", () => {
    expect(withReviewCleared(profile!, null).rows.every((r) => r.percentiles === null)).toBe(true);
  });
});
