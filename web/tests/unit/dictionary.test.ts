import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { PII_LABEL } from "@/lib/inspect-view";
import { onceOnlyRoles, parseRoles, readRoles, reviewRoles } from "@/lib/server/dictionary";
import { read, rel, REPO, sourceFiles } from "../helpers/source";

// Slice 3b-2, criterion 5: the role picker's roles come from config/dictionary/loan_tape.yaml,
// read on the server the way lib/server/catalogue.ts reads the checks. No second copy in code.

const DICTIONARY = path.join(REPO, "config", "dictionary", "loan_tape.yaml");
const text = readFileSync(DICTIONARY, "utf8");
/** The ids as the engine's dictionary holds them, read here with a plain pattern. */
const ids = [...text.matchAll(/^ {2}- id: ([a-z_]+)\s*$/gm)].map((m) => m[1]!);

describe("parseRoles", () => {
  it("reads every role of the dictionary, in its order, with its label", () => {
    const roles = parseRoles(text);
    expect(roles.length).toBeGreaterThan(30);
    expect(roles.map((r) => r.id)).toEqual(ids);
    expect(roles.find((r) => r.id === "loan_id")).toEqual({ id: "loan_id", label: "Loan id", multiple: false });
    expect(roles.find((r) => r.id === "remarks")?.multiple).toBe(true);
    expect(roles.find((r) => r.id === "dpd")?.label).toBe("Days past due");
    expect(roles.every((r) => r.label.length > 0)).toBe(true);
  });

  it("reads each role's `multiple` flag (D66), as the file holds it", () => {
    const flags = [...text.matchAll(/^ {2}- id: ([a-z_]+)\s*$[\s\S]*?^ {4}multiple: (true|false)\s*$/gm)].map((m) => [m[1], m[2] === "true"]);
    expect(flags).toHaveLength(ids.length);
    expect(parseRoles(text).map((r) => [r.id, r.multiple])).toEqual(flags);
  });

  it("lists the once-only roles from the flag, never a copy", () => {
    const roles = parseRoles(text);
    expect(onceOnlyRoles(roles)).toEqual(roles.filter((r) => !r.multiple).map((r) => r.id));
    expect(onceOnlyRoles(roles)).toContain("loan_id");
    expect(onceOnlyRoles(roles)).not.toContain("remarks");
  });

  it("reads a role with no readable flag as once-only, the side that asks the person", () => {
    const roles = parseRoles(["roles:", "  - id: a_role", "    label: A role", "  - id: b_role", "    label: B role", "    multiple: maybe"].join("\n"));
    expect(roles.map((r) => r.multiple)).toEqual([false, false]);
  });

  it("reads the outcome role's label, which the outcome column shows", () => {
    expect(parseRoles(text).find((r) => r.id === "outcome")?.label).toBe("Outcome");
  });

  it("the picker offers every role but outcome (D61 as amended)", () => {
    const offered = reviewRoles(parseRoles(text)).map((r) => r.id);
    expect(offered).not.toContain("outcome");
    expect(offered).toHaveLength(ids.length - 1);
  });

  it("reads only the roles section, and skips an entry it cannot read whole", () => {
    const planted = [
      "token_aliases:",
      "  - id: not_a_role",
      "    label: Not a role",
      "roles:",
      "  - id: loan_id",
      "    label: Loan id",
      "  - id: quoted",
      '    label: "Quoted label"',
      "  - id: hidden",
      "    label: Has\u200bzero width",
      "  - id: no_label",
      "    expected_type: id",
      "  - id: income",
      "    label: Income",
      "next_section:",
      "  - id: after",
      "    label: After",
    ].join("\n");
    expect(parseRoles(planted)).toEqual([
      { id: "loan_id", label: "Loan id", multiple: false },
      { id: "income", label: "Income", multiple: false },
    ]);
  });

  it("reads the file beside web/, and gives an empty list when it cannot", async () => {
    expect((await readRoles(path.join(REPO, "web"))).map((r) => r.id)).toEqual(ids);
    expect(await readRoles(path.join(REPO, "no-such-folder", "web"))).toEqual([]);
  });
});

describe("no second copy of the role list in the web source (fix round 1, item 20)", () => {
  const roles = parseRoles(text);
  // The PII class labels (lib/inspect-view.ts, PII_LABEL) name the engine's classes, a list of
  // their own. A role whose label is also a class label is the class list there, not a copy of
  // the roles, so PII_LABEL's own lines are taken out. Every other line is checked.
  const CLASS_LABELS = new Set(Object.values(PII_LABEL));
  const withoutClassList = (f: string) => {
    const source = read(f);
    if (rel(f) !== "lib/inspect-view.ts") return source;
    return source.replace(/export const PII_LABEL[\s\S]*?\n\};\n/, "");
  };
  const quoted = (word: string) => new RegExp(`["'\`]${word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}["'\`]`);
  const pairIn = (source: string, id: string, label: string) =>
    source.split("\n").some((line) => new RegExp(`\\b${id}\\b`).test(line) && quoted(label).test(line));

  it("checks every role of the dictionary", () => {
    expect(roles.length).toBe(ids.length);
  });

  it.each(roles.map((r) => [r.id, r.label]))("no web source line pairs %s with its label", (id, label) => {
    const hits = sourceFiles()
      .filter((f) => pairIn(withoutClassList(f), id, label))
      .map(rel);
    expect(hits).toEqual([]);
  });

  it("no web source file holds the quoted labels of three or more roles", () => {
    const labels = roles.map((r) => quoted(r.label));
    const hits = sourceFiles().filter((f) => labels.filter((l) => l.test(withoutClassList(f))).length >= 3).map(rel);
    expect(hits).toEqual([]);
  });

  it("takes out PII_LABEL only, which holds 8 role labels", () => {
    expect(roles.filter((r) => CLASS_LABELS.has(r.label)).length).toBe(8);
    const inspect = sourceFiles().find((f) => rel(f) === "lib/inspect-view.ts")!;
    expect(withoutClassList(inspect)).not.toContain("quasi_gender");
    expect(withoutClassList(inspect).length).toBeGreaterThan(read(inspect).length - 600);
  });

  it("control: both checks find a copied entry", () => {
    expect(pairIn('  { id: "loan_id", label: "Loan id" },', "loan_id", "Loan id")).toBe(true);
    expect(pairIn('  { id: "loan_id", label: "Loan" },', "loan_id", "Loan id")).toBe(false);
    const copy = '["Loan id", "Customer id", "Product"]';
    expect(roles.filter((r) => quoted(r.label).test(copy)).length).toBe(3);
  });
});
