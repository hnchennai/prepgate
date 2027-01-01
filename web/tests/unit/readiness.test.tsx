import { readFileSync } from "node:fs";
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { ReadinessCard, type CardContext } from "@/app/runs/[runId]/readiness/readiness-card";
import { stat, utimes } from "node:fs/promises";
import { checkRowAnchor, checksPageAnchors } from "@/lib/check-anchors";
import { landOn, type RowDocument, type RowElement } from "@/lib/land-row";
import { parseColumnNames, parseColumnsPii, parseFindings } from "@/lib/inspect-view";
import { boundNeeds, isConfigText, parseScores, readinessPanel, type Result, type Scores } from "@/lib/readiness-view";
import * as words from "@/lib/readiness-words";
import { readCatalogue } from "@/lib/server/catalogue";
import { MAX_CONFIG_BYTES, parseNeeds, readNeeds, readNeedsFor } from "@/lib/server/readiness-config";
import { MAX_SCORES_BYTES, readScores } from "@/lib/server/run-store";
import type { Job } from "@/lib/stage";
import { bannedWordsIn } from "../helpers/banned";
import { makeHome, runRecord, writeRun } from "../helpers/fixtures";
import { read, REPO, sourceFiles, WEB } from "../helpers/source";

// Slice 4b: the readiness cards (spec section 8, D68 to D70), on scores.json files the real engine
// wrote (tests/fixtures/readiness, made by make.sh from the synthetic ci tape).

const FIXTURES = path.join(WEB, "tests", "fixtures", "readiness");
const raw = (name: "defaults" | "reviewed", file: "scores.json" | "columns.json" | "findings.json") =>
  JSON.parse(readFileSync(path.join(FIXTURES, name, file), "utf8")) as Record<string, unknown>;
const scores = (name: "defaults" | "reviewed") => parseScores(raw(name, "scores.json"))!;
const result = (name: "defaults" | "reviewed", useCase: string) => scores(name).results.find((r) => r.useCase === useCase)!;
const clone = <T,>(v: T): T => JSON.parse(JSON.stringify(v)) as T;

const roleLabels: Record<string, string> = { loan_id: "Loan id", product: "Product" };
async function context(name: "defaults" | "reviewed", useCase: string, scored?: Result): Promise<CardContext> {
  const names: Record<number, string> = {};
  for (const [position, entry] of parseColumnNames(raw(name, "columns.json")) ?? []) names[position] = entry.name;
  const catalogue = await readCatalogue(WEB);
  const checkNames: Record<string, string> = {};
  for (const [id, entry] of catalogue) if (entry.name) checkNames[id] = entry.name;
  const r = scored ?? result(name, useCase);
  const needs = boundNeeds(await readNeedsFor(WEB, r.config.file), r);
  const identifiers = new Set<number>();
  for (const [position, pii] of parseColumnsPii(raw(name, "columns.json")) ?? []) if (pii.tag?.direct) identifiers.add(position);
  const anchors = checksPageAnchors(parseFindings(raw(name, "findings.json"))!.findings);
  return { runId: "0a1b2c3d4e5f60718293a4b5c6d7e8f9", names, roleLabel: (r) => roleLabels[r] ?? "Another role", checkNames, needs, identifiers, anchors };
}
async function card(name: "defaults" | "reviewed", useCase: string, edit?: (r: Result) => Result) {
  const r = edit ? edit(result(name, useCase)) : result(name, useCase);
  return renderToStaticMarkup(<ReadinessCard result={r} ctx={await context(name, useCase, r)} />);
}
const text = (html: string) =>
  html
    .replace(/<[^>]+>/g, " ")
    .replace(/&#x27;/g, "'")
    .replace(/&quot;/g, '"')
    .replace(/&amp;/g, "&")
    .replace(/\s+/g, " ");

describe("scores.json read (criteria 3, 12, 13)", () => {
  it("reads every result of the real engine's file, in file order, with the engine's verdict", () => {
    expect(scores("defaults").results.map((r) => [r.useCase, r.verdict])).toEqual([
      ["credit_model", "not_ready"],
      ["rag_llm", "not_ready"],
      ["collections_bot", "ready"],
    ]);
    expect(scores("reviewed").results.map((r) => r.verdict)).toEqual(["ready_with_fixes", "not_ready", "ready"]);
  });

  it("keeps the verdict as written: a file whose gates all pass but says not_ready stays not_ready", () => {
    const doc = clone(raw("reviewed", "scores.json")) as { results: Record<string, unknown>[] };
    doc.results[0]!.verdict = "not_ready";
    expect(parseScores(doc)!.results[0]!.verdict).toBe("not_ready");
  });

  it("puts failed gates first, in the file's order (scenario 5)", () => {
    const doc = clone(raw("defaults", "scores.json")) as { results: { gates: { met: boolean }[] }[] };
    doc.results[0]!.gates.reverse();
    const gates = parseScores(doc)!.results[0]!.gates;
    const failed = gates.filter((g) => !g.met).map((g) => g.id);
    expect(gates.slice(0, failed.length).map((g) => g.id)).toEqual(failed);
    expect(failed).toEqual(["core_fields", "unique_loan_key"]);
    expect(result("defaults", "credit_model").gates[0]!.id).toBe("unique_loan_key");
  });

  it("never keeps the `column` text of scores.json: a column is kept by its position only", () => {
    const doc = clone(raw("defaults", "scores.json"));
    const marked = JSON.stringify(doc).replace(/"column":"[^"]*"/g, '"column":"ZZCANARY_COLUMN"');
    const parsed = parseScores(JSON.parse(marked));
    expect(parsed).not.toBeNull();
    expect(JSON.stringify(parsed)).not.toContain("ZZCANARY_COLUMN");
    expect(JSON.stringify(parsed)).not.toContain("loanAccountNumber");
  });

  it.each([
    ["no results", (d: Record<string, unknown>) => (d.results = [])],
    ["a schema it does not know", (d: Record<string, unknown>) => (d.schema_version = "2.0")],
    ["a verdict it does not know", (d: { results: Record<string, unknown>[] }) => (d.results[0]!.verdict = "maybe")],
    ["a gate with no met", (d: { results: { gates: Record<string, unknown>[] }[] }) => delete d.results[0]!.gates[0]!.met],
    ["a share above one", (d: { results: { score: { after: { checks: Record<string, unknown>[] } } }[] }) => (d.results[0]!.score.after.checks[0]!.pass_share = 2)],
    ["a config hash that is not one", (d: { results: { config: Record<string, unknown> }[] }) => (d.results[1]!.config.sha256 = "abc")],
    ["a cannot-tell line with a control character", (d: { results: { cannot_tell: { text: string }[] }[] }) => (d.results[2]!.cannot_tell[0]!.text = "a\u0000b")],
  ])("refuses the whole file, never a partial card: %s", (_name, edit) => {
    const doc = clone(raw("defaults", "scores.json"));
    (edit as (d: unknown) => void)(doc);
    expect(parseScores(doc)).toBeNull();
  });

  it("caps the read: a file over the cap is unreadable, under it reads", async () => {
    // Measured 24 Dec 2026: 1,277,743 bytes for 1,000 columns and three use cases.
    expect(MAX_SCORES_BYTES).toBe(8 * 1024 * 1024);
    const home = await makeHome();
    const runId = "0a1b2c3d4e5f60718293a4b5c6d7e8f9";
    const dir = await writeRun(home, runId, runRecord(runId));
    expect((await readScores(home, runId)).kind).toBe("missing");
    await mkdir(path.join(dir, "bundle"), { recursive: true });
    const file = path.join(dir, "bundle", "scores.json");
    const body = readFileSync(path.join(FIXTURES, "defaults", "scores.json"), "utf8");
    await writeFile(file, body);
    expect((await readScores(home, runId)).kind).toBe("ok");
    expect((await readScores(home, runId, body.length - 1)).kind).toBe("unreadable");
    await writeFile(file, body.slice(0, 5000));
    expect((await readScores(home, runId)).kind).toBe("unreadable");
  });
});

describe("the checks page's anchors (criterion 8)", () => {
  it("keeps each finding's first column position from the real engine's findings.json", () => {
    const findings = parseFindings(raw("defaults", "findings.json"))!.findings;
    const unique = findings.find((f) => f.checkId === "UNQ-002")!;
    expect(unique.position).toBe(1);
    expect(findings.filter((f) => typeof f.position === "number").length).toBeGreaterThan(40);
  });
});

describe("before scores.json (criterion 2)", () => {
  const job = (state: Job["state"]): Job => ({ job: "apply", state, errorCode: null, startedAt: null, finishedAt: null }) as unknown as Job;
  const ok = { kind: "ok", scores: { results: [] } as Scores } as const;
  it.each([
    [null, false, "not_applied"],
    [{ job: "inspect", state: "done" } as unknown as Job, false, "not_applied"],
    [job("running"), false, "applying"],
    [job("failed"), false, "apply_failed"],
    [job("cancelled"), false, "apply_cancelled"],
    [null, true, "expired"],
  ] as const)("job %j, expired %s: %s, never a verdict", (j, expired, kind) => {
    expect(readinessPanel(j, expired, ok).kind).toBe(kind);
    expect(words.PANEL_WORDS[kind as keyof typeof words.PANEL_WORDS]).toMatch(/\.$/);
  });
  it("a finished Apply with no readable file says so, with no card", () => {
    expect(readinessPanel(job("done"), false, { kind: "unreadable" }).kind).toBe("unreadable");
    expect(readinessPanel(job("done"), false, { kind: "missing" }).kind).toBe("unreadable");
    expect(readinessPanel(job("done"), false, ok).kind).toBe("cards");
  });
});

describe("gate words (criterion 4, fix round 1 items 5 to 7)", () => {
  const engineReasons = () => {
    const source = read(path.join(REPO, "engine", "src", "prepgate_engine", "readiness", "score.py"));
    return [...source.matchAll(/^REASON_[A-Z_]+ = "([a-z_]+)"$/gm)].map((m) => m[1]!);
  };
  const gate = (name: "defaults" | "reviewed", useCase: string, id: string) => result(name, useCase).gates.find((g) => g.id === id)!;
  it("has a sentence for every reason code the scorer writes, in one place", () => {
    const codes = engineReasons();
    expect(codes.length).toBeGreaterThanOrEqual(10);
    for (const code of codes) expect(words.gateReasonWords(code), code).not.toBe(words.UNKNOWN_GATE_REASON);
  });
  it("falls back to a sentence naming no data for a code it does not know", () => {
    expect(words.gateReasonWords("some_new_code")).toBe(words.UNKNOWN_GATE_REASON);
    expect(words.gateReasonWords(null)).toBe(words.UNKNOWN_GATE_REASON);
    expect(words.UNKNOWN_GATE_REASON).not.toContain("some_new_code");
  });
  it("says what each gate kind measured, against what it needs or allows", () => {
    expect(words.measureWords(gate("defaults", "credit_model", "unique_loan_key"))).toBe("Repeated or emptied keys: 10.0%. Allowed: at most 0.5%.");
    expect(words.measureWords(gate("defaults", "credit_model", "core_fields"))).toBe("Lowest fill of these columns: 90.0%. Needed: at least 95.0%.");
    expect(words.measureWords(gate("defaults", "credit_model", "no_unmasked_direct_identifiers"))).toBe("Columns that fail: 0. Allowed: none.");
    expect(words.measureWords(gate("defaults", "credit_model", "outcome_named"))).toBe("An outcome column is named.");
    expect(words.measureWords(gate("defaults", "credit_model", "outcome_filled"))).toBe("Rows with an outcome: 100%. Needed: at least 99.0%.");
    expect(words.measureWords(gate("defaults", "credit_model", "outcome_both_classes"))).toBe("Classes: 2. Needed: exactly 2.");
    expect(words.measureWords(gate("defaults", "credit_model", "protected_attributes"))).toBe("Protected columns with no choice recorded: 0. Allowed: none.");
    expect(words.measureWords(gate("defaults", "rag_llm", "free_text_actions_recorded"))).toBe("Free-text columns with no action a person chose: 1. Allowed: none.");
    expect(words.measureWords(gate("defaults", "rag_llm", "roles_or_descriptions"))).toMatch(/^Columns with a confirmed role or a description: [\d.]+%\. Needed: at least 90\.0%\.$/);
    expect(words.measureWords(gate("defaults", "collections_bot", "dpd_not_negative"))).toBe("Negative cells: 0% of filled cells. Allowed: none.");
    const dpd = gate("defaults", "collections_bot", "dpd_not_negative");
    expect(words.measureWords({ ...dpd, measured: 0.0009 })).toBe("Negative cells: under 0.1% of filled cells. Allowed: none.");
    const shared = gate("defaults", "collections_bot", "mobile_not_shared");
    expect(words.measureWords({ ...shared, measured: 0.034 })).toBe("Shared numbers: 3.4%. Allowed: at most 2.0%.");
    expect(words.measureWords(gate("defaults", "collections_bot", "mobile_valid"))).toMatch(/^Valid numbers: [\d.]+% of data rows\. Needed: at least 90\.0%\.$/);
    // A column's own share reads as a sentence too, never a bare number after the role.
    expect(words.columnNote(dpd, { ...dpd.columns[0]!, share: 0.0009 }, () => "Days past due")).toBe("Days past due, role suggested, not confirmed. Under 0.1% of filled cells negative.");
  });
  it("words a check_share gate by its share kind when the kind is not the one its check's words were written for (round 2 item 1)", () => {
    const dpd = gate("defaults", "collections_bot", "dpd_not_negative");
    const pass = { ...dpd, measured: 1, detail: { ...dpd.detail, shareKind: "pass_over_examined" } };
    expect(words.measureWords(pass)).toBe("Passing cells: 100% of cells checked. Allowed: none.");
    expect(words.columnNote(pass, { ...dpd.columns[0]!, share: 1 }, () => "Days past due")).toBe("Days past due, role suggested, not confirmed. 100% of cells checked pass.");
    const valid = { ...dpd, measured: 0.5, detail: { ...dpd.detail, shareKind: "valid_over_rows" } };
    expect(words.measureWords(valid)).toBe("Passing cells: 50.0% of data rows. Allowed: none.");
  });
  it("never prints VAL-030's capped class count as exact", () => {
    const classes = gate("defaults", "credit_model", "outcome_both_classes");
    const more = { ...classes, met: false, measured: 3, detail: { ...classes.detail, distinctClasses: 3, moreThanRequired: true } };
    expect(words.measureWords(more)).toBe("More than 2 classes. Needed: exactly 2.");
  });
  it("keeps the needed value when nothing was measured", () => {
    const rag = gate("defaults", "rag_llm", "roles_or_descriptions");
    expect(words.measureWords({ ...rag, measured: null })).toBe("Not measured. Needed: at least 90.0%.");
  });
  it("words a failing identifier column by its own reason: free text and identifier columns differ", () => {
    const g = gate("defaults", "rag_llm", "no_unmasked_direct_identifiers_anywhere");
    const note = (reason: string, identifier: boolean) => words.identifierNote({ ...g.columns[0]!, reason }, identifier);
    expect(note("free_text_may_hold_names", false)).toBe("Free text. Found IDs were replaced in it, but it may still hold names.");
    expect(note("kept", true)).toBe("An identifier column kept as it is.");
    expect(note("kept", false)).toBe("Free text kept with no reason given.");
    expect(note("not_masked", true)).toBe("An identifier column not tokenised, redacted or dropped.");
    expect(note("not_masked", false)).toBe("Free text not redacted, dropped or with its IDs replaced.");
    expect(note("no_mask_event", true)).toBe("Its masking has no event in lineage.");
    expect(words.identifierNote({ ...g.columns[0]!, reason: "residual_hits_kept", hitsByClass: [["aadhaar", 38]] }, true)).toBe("The residual scan found 38 Aadhaar in it, and they were kept.");
  });
  it("says what the protected-attributes gate rests on", () => {
    expect(words.restsOnWords(gate("defaults", "credit_model", "protected_attributes"))).toBe(words.RESTS_ON_ROLES);
    expect(words.restsOnWords(gate("defaults", "credit_model", "no_unmasked_direct_identifiers"))).toBe(words.RESTS_ON_DETECTION);
    expect(words.RESTS_ON_DETECTION).toBe("Rests on PII detection. It cannot see a column that detection missed.");
  });
});

describe("the card (criteria 3 to 11, fix round 1)", () => {
  it("reads verdict word, then gates, then score, then why or warnings, then cannot tell, then config", async () => {
    for (const [name, marker] of [["defaults", 'data-testid="warnings"'], ["reviewed", 'data-testid="fix-reasons"']] as const) {
      const html = await card(name, "credit_model");
      const order = ['data-testid="verdict"', 'data-testid="gates"', 'data-testid="score"', marker, 'data-testid="cannot-tell"', 'data-testid="card-config"'].map((m) => html.indexOf(m));
      expect(order.every((i) => i > -1), name).toBe(true);
      expect([...order].sort((a, b) => a - b), name).toEqual(order);
    }
  });

  it("says under the verdict why: the first failed gate, or the count of reasons with a link down (item 9)", async () => {
    const notReady = await card("defaults", "credit_model");
    const line = (html: string) => text(html.slice(html.indexOf('data-testid="verdict-why"'), html.indexOf('data-testid="gates"'))).replace(/\s+([,.:])/g, "$1");
    expect(line(notReady)).toContain("2 gates not met. First: A unique loan key with 0.5% or fewer duplicates.");
    const one = await card("defaults", "credit_model", (r) => ({ ...r, gates: r.gates.map((g) => (g.id === "core_fields" ? { ...g, met: true } : g)) }));
    expect(line(one)).toContain("First failed gate: A unique loan key with 0.5% or fewer duplicates.");
    const fixes = await card("reviewed", "credit_model");
    expect(line(fixes)).toContain("2 warnings: protected attributes kept by default, and columns that may leak the outcome. Details below the score.");
    const mixed = await card("reviewed", "credit_model", (r) => ({ ...r, verdictReasons: ["score_below_threshold", "warnings"] }));
    expect(line(mixed)).toContain("3 reasons: score under the ready line, protected attributes kept by default, and columns that may leak the outcome.");
    const unmeasured = await card("reviewed", "credit_model", (r) => ({ ...r, verdictReasons: ["score_not_measurable"] }));
    expect(line(unmeasured)).toContain("1 reason: score not measurable. Details below the score.");
    expect(fixes).toMatch(/data-testid="verdict-why"[\s\S]*?href="#why-credit_model"/);
    expect(fixes).toContain('id="why-credit_model"');
    expect(await card("defaults", "collections_bot")).not.toContain('data-testid="verdict-why"');
  });

  it("shows the export mark under the verdict on the collections card too (item 10)", async () => {
    const html = await card("defaults", "collections_bot");
    const head = text(html.slice(0, html.indexOf('data-testid="gates"')));
    expect(head).toContain("The masked file is not for live outreach.");
  });

  it("never recomputes the verdict: not_ready with every gate met stays Not ready", async () => {
    const html = await card("reviewed", "credit_model", (r) => ({ ...r, verdict: "not_ready", verdictReasons: [] }));
    expect(result("reviewed", "credit_model").gates.every((g) => g.met)).toBe(true);
    expect(html).toContain('data-verdict="not_ready"');
    expect(text(html)).toContain("Not ready");
  });

  it("shows a failed gate's what-it-needs line from config, and none on a met gate (D69)", async () => {
    const html = await card("defaults", "credit_model");
    const gates = html.split('data-testid="gate"').slice(1);
    expect(gates[0]).toContain('data-gate="unique_loan_key"');
    expect(text(gates[0]!)).toContain("What it needs: A loan id column with almost no repeated or emptied keys in the export.");
    const met = gates.filter((g) => g.includes('data-met="true"'));
    expect(met.length).toBeGreaterThan(0);
    for (const g of met) expect(g).not.toContain("gate-needs");
    expect(html).not.toContain(words.NEEDS_STALE);
  });

  it("shows no needs line, and one fixed sentence, when the config changed since the run (item 1)", async () => {
    const html = await card("defaults", "credit_model", (r) => ({ ...r, config: { ...r.config, sha256: "0".repeat(64) } }));
    expect(html).not.toContain("gate-needs");
    expect(html.split(words.NEEDS_STALE.replace(/'/g, "&#x27;")).length - 1).toBe(1);
  });

  it("names a gate's columns by their safe name in mono, joined by position (D54)", async () => {
    const html = await card("defaults", "credit_model");
    expect(html).toMatch(/<span class="font-mono text-mono">loanAccountNumber<\/span>/);
    const cols = parseColumnNames(raw("defaults", "columns.json"))!;
    expect(cols.get(1)!.name).toBe("loanAccountNumber");
    // The page uses columns.json, not the text in scores.json: a renamed header in columns.json wins.
    const ctx = await context("defaults", "credit_model");
    const renamed = renderToStaticMarkup(<ReadinessCard result={result("defaults", "credit_model")} ctx={{ ...ctx, names: { ...ctx.names, 1: "loan_ref_safe" } }} />);
    expect(renamed).toContain(">loan_ref_safe<");
  });

  it("says a detection gate rests on detection, and the RAG free-text column is worded as free text", async () => {
    expect(text(await card("defaults", "credit_model"))).toContain(words.RESTS_ON_DETECTION);
    const rag = text(await card("defaults", "rag_llm"));
    expect(rag).toContain("collectorRemarks : Free text. Found IDs were replaced in it, but it may still hold names.");
    expect(rag).not.toContain("A column of a direct identifier is not masked whole");
    // Round 2 item 4: the "Failing: ..." line says it, so the generic reason is not repeated.
    expect(rag).toContain("Failing: 1 column of free text that may hold names.");
    expect(rag).not.toContain(words.gateReasonWords("direct_identifier_unmasked"));
  });

  it("words a kept column by whether detection called it an identifier (item 7)", async () => {
    const kept = (r: Result): Result => ({
      ...r,
      gates: r.gates.map((g) => (g.id === "no_unmasked_direct_identifiers_anywhere" ? { ...g, columns: g.columns.map((c) => ({ ...c, reason: "kept", keepReasonGiven: false })) } : g)),
    });
    const html = text(await card("defaults", "rag_llm", kept));
    expect(html).toContain("collectorRemarks : Free text kept with no reason given.");
    expect(html).not.toContain("An identifier column kept");
  });

  it("drops the repeated and emptied breakdown when every count is 0 (item 11)", async () => {
    const r = (await card("defaults", "credit_model", (x) => ({
      ...x,
      gates: x.gates.map((g) => (g.id === "unique_loan_key" ? { ...g, detail: { ...g.detail, rowsAffected: 0, rowsDuplicateOnly: 0, rowsRedactedOnly: 0, rowsDuplicateAndRedacted: 0 } } : g)),
    })));
    expect(text(r)).not.toContain("0 repeated only");
    expect(text(await card("defaults", "credit_model"))).toContain("0 repeated only, 40 emptied only, 0 both");
  });

  it("says why Ready with fixes, naming each warning's columns (criterion 6)", async () => {
    const html = await card("reviewed", "credit_model");
    const why = text(html.slice(html.indexOf('data-testid="fix-reasons"'), html.indexOf('data-testid="cannot-tell"')));
    expect(why).toContain("2 protected attributes were kept by the default choice, not by a person:");
    expect(why).toContain("gender");
    expect(why).toContain("maritalStatus");
    expect(why).toContain("4 columns may hold facts known only after the outcome:");
    expect(why).toContain("settlementFlag");
    const below = words.fixReasons({ ...result("reviewed", "credit_model"), verdictReasons: ["score_below_threshold"] });
    expect(below).toEqual([{ kind: "text", reason: "score_below_threshold", text: "The score after Apply, 99.96, is under the ready line of 85." }]);
    expect(words.fixReasons({ ...result("reviewed", "credit_model"), verdictReasons: ["score_not_measurable"] })[0]).toMatchObject({ kind: "text" });
  });

  it("shows the score after Apply with before beside it, and the checks that lost points (D70)", async () => {
    const html = await card("defaults", "rag_llm");
    const t = text(html);
    expect(t).toContain("99.11 after Apply, out of 100.");
    expect(t).toContain("Before Apply 99.11.");
    const lost = html.split('data-testid="lost-point"').slice(1);
    expect(lost.length).toBe(1);
    expect(lost[0]).toMatch(/href="\/runs\/0a1b2c3d4e5f60718293a4b5c6d7e8f9\/checks#check-CMP-001[^"]*"/);
    expect(text(lost[0]!)).toContain("0.89");
  });

  it("puts the before and after pass shares in their own cells, and the check name inside the link (item 12)", async () => {
    const edit = (r: Result): Result => ({
      ...r,
      score: {
        ...r.score,
        before: { ...r.score.before, checks: r.score.before.checks.map((c) => (c.checkId === "CMP-001" ? { ...c, passShare: 0.5 } : c)) },
        after: { ...r.score.after, checks: r.score.after.checks.map((c) => (c.checkId === "CMP-001" ? { ...c, passShare: 0.75 } : c)) },
      },
    });
    const html = await card("defaults", "rag_llm", edit);
    const row = html.slice(html.indexOf('data-testid="lost-point"'), html.indexOf("</tr>", html.indexOf('data-testid="lost-point"')));
    const cells = [...row.matchAll(/<td[^>]*>([\s\S]*?)<\/td>/g)].map((m) => text(m[1]!).trim());
    expect(cells.slice(0, 2)).toEqual(["50.0%", "75.0%"]);
    expect(row).toMatch(/<a [^>]*>[\s\S]*CMP-001[\s\S]*Missing values[\s\S]*<\/a>/);
  });

  it("sorts lost points by points lost after Apply and opens the rest behind Show more", async () => {
    const many = (r: Result): Result => ({
      ...r,
      score: {
        ...r.score,
        after: { ...r.score.after, lostPoints: Array.from({ length: 8 }, (_, i) => ({ checkId: `VAL-0${10 + i}`, points: i / 10 })) },
      },
    });
    const html = await card("defaults", "credit_model", many);
    const ids = [...html.matchAll(/data-testid="lost-point" data-check="([A-Z-0-9]+)"/g)].map((m) => m[1]);
    expect(ids).toEqual(["VAL-017", "VAL-016", "VAL-015", "VAL-014", "VAL-013", "VAL-012", "VAL-011", "VAL-010"]);
    expect(text(html)).toContain("Show 3 more checks that lost points");
    expect(html.indexOf("<details")).toBeLessThan(html.indexOf('data-check="VAL-012"'));
  });

  it("says a score that could not be measured is not measurable, and still shows the before score", async () => {
    const html = await card("defaults", "credit_model", (r) => ({ ...r, score: { ...r.score, after: { ...r.score.after, score: null } } }));
    expect(text(html)).toContain("The score after Apply could not be measured");
    expect(text(html)).toContain("Before Apply 99.96.");
  });

  it("lists cannot-tell lines in config order, and the export mark on collections (criterion 9)", async () => {
    const r = result("defaults", "collections_bot");
    const html = await card("defaults", "collections_bot");
    const t = text(html);
    let at = 0;
    for (const item of r.cannotTell) {
      const i = t.indexOf(item.text, at);
      expect(i, item.id).toBeGreaterThanOrEqual(at);
      at = i;
    }
    expect(t).toContain("The masked export is marked not for live outreach.");
    expect(t).not.toContain("not_for_live_outreach");
  });

  it("shows the config file, version and a short SHA-256 in mono at the card's foot (criterion 10)", async () => {
    const r = result("defaults", "credit_model");
    const html = await card("defaults", "credit_model");
    expect(html).toContain(`<span class="font-mono text-mono">${r.config.file}</span>`);
    expect(html).toContain(`>${r.config.sha256.slice(0, 12)}</span>`);
    expect(html.indexOf('data-testid="card-config"')).toBeGreaterThan(html.indexOf('data-testid="cannot-tell"'));
  });

  it("links a gate's check to the checks page row that has it", async () => {
    const ctx = await context("defaults", "credit_model");
    const html = await card("defaults", "credit_model");
    const links = [...html.matchAll(/checks#([^"]+)"/g)].map((m) => m[1]!);
    expect(links).toContain("check-UNQ-002");
    for (const link of links) expect(ctx.anchors.ids.has(link), link).toBe(true);
  });
});

describe("the checks page's anchors (item 8)", () => {
  it("gives every row exactly one anchor, on the row, and a check's first row is where a check link lands", () => {
    const findings = parseFindings(raw("defaults", "findings.json"))!.findings;
    const anchors = checksPageAnchors(findings);
    expect(anchors.byRow.size).toBe(findings.length);
    expect(new Set(anchors.byRow.values()).size).toBe(findings.length);
    for (const [checkId, id] of anchors.firstRow) expect([...anchors.byRow.entries()].find(([f]) => f.checkId === checkId)![1]).toBe(id);
  });
});

describe("anchors when rows share a check and a column (item 8)", () => {
  it("never gives an id twice, and a check-level link lands on the check's first row", () => {
    const base = parseFindings(raw("defaults", "findings.json"))!.findings.find((f) => f.checkId === "UNQ-002")!;
    const rows = [{ ...base }, { ...base }, { ...base }, { ...base, position: null }];
    const anchors = checksPageAnchors(rows);
    expect([...anchors.byRow.values()]).toEqual(["check-UNQ-002", "check-UNQ-002-col-1", "check-UNQ-002-row-3", "check-UNQ-002-row-4"]);
    expect(checkRowAnchor(anchors, "UNQ-002", 1)).toBe("check-UNQ-002");
    expect(checkRowAnchor(anchors, "UNQ-002")).toBe("check-UNQ-002");
  });
});

describe("landing on a checks page row (item 8)", () => {
  type Fake = RowElement & { attrs: Map<string, string>; focused: number };
  const el = (id: string, testid = "check-row"): Fake => {
    const attrs = new Map([["data-testid", testid]]);
    return {
      id,
      open: false,
      attrs,
      focused: 0,
      getAttribute: (k) => attrs.get(k) ?? null,
      setAttribute: (k, v) => void attrs.set(k, v),
      removeAttribute: (k) => void attrs.delete(k),
      focus() {
        this.focused += 1;
      },
    };
  };
  const doc = (els: Fake[]): RowDocument => ({
    getElementById: (id) => els.find((e) => e.id === id) ?? null,
    querySelectorAll: () => els.filter((e) => e.attrs.has("data-landed")),
  });
  it("marks, opens and focuses the row the hash names, and unmarks the row landed on before", () => {
    const a = el("check-CMP-001");
    const b = el("check-UNQ-002-col-1");
    const d = doc([a, b]);
    expect(landOn(d, "#check-CMP-001")).toBe("check-CMP-001");
    expect([a.attrs.get("data-landed"), a.open, a.attrs.get("tabindex"), a.focused]).toEqual(["true", true, "-1", 1]);
    expect(landOn(d, "#check-UNQ-002-col-1")).toBe("check-UNQ-002-col-1");
    expect(b.attrs.get("data-landed")).toBe("true");
    expect(a.attrs.has("data-landed")).toBe(false);
  });
  it("lands on nothing for an empty hash, an id that is not a row, or a bad escape", () => {
    const other = el("check-X", "something-else");
    const row = el("check-CMP-001");
    const d = doc([other, row]);
    landOn(d, "#check-CMP-001");
    for (const hash of ["", "#", "#check-X", "#%E0%A4%A", "#missing"]) {
      expect(landOn(d, hash), hash).toBeNull();
      expect(other.attrs.has("data-landed")).toBe(false);
    }
    expect(row.attrs.has("data-landed")).toBe(false);
  });
});

describe("the needs lines (criterion 5, fix round 1 items 1 and 2)", () => {
  it("reads one line per gate of each readiness config, by gate id", async () => {
    const needs = await readNeeds(WEB);
    expect([...needs.keys()].sort()).toEqual(["collections_bot", "credit_model", "rag_llm"]);
    for (const r of scores("defaults").results) {
      const lines = needs.get(r.useCase)!;
      expect([...lines.keys()].sort(), r.useCase).toEqual(r.gates.map((g) => g.id).sort());
    }
  });
  it("hashes the bytes it read, as the engine does, and binds the lines to that hash", async () => {
    for (const r of scores("defaults").results) {
      const read = (await readNeedsFor(WEB, r.config.file))!;
      expect(read.sha256, r.useCase).toBe(r.config.sha256);
      expect(boundNeeds(read, r)).toBe(read.needs);
      expect(boundNeeds(read, { ...r, config: { ...r.config, sha256: "f".repeat(64) } })).toBeNull();
      expect(boundNeeds(null, r)).toBeNull();
    }
  });
  it("reads the file again when it changes within a process", async () => {
    const dir = path.join(await makeHome(), "web");
    await mkdir(path.join(dir, "..", "config", "readiness"), { recursive: true });
    const file = path.join(dir, "..", "config", "readiness", "x.yaml");
    await writeFile(file, "use_case: x\ngates:\n  - id: a\n    needs: First line.\n");
    expect([...(await readNeedsFor(dir, "readiness/x.yaml"))!.needs]).toEqual([["a", "First line."]]);
    await writeFile(file, "use_case: x\ngates:\n  - id: a\n    needs: Second line.\n");
    const { mtime } = await stat(file);
    await utimes(file, mtime, new Date(mtime.getTime() + 5000));
    expect([...(await readNeedsFor(dir, "readiness/x.yaml"))!.needs]).toEqual([["a", "Second line."]]);
    expect(await readNeedsFor(dir, "../x.yaml")).toBeNull();
  });
  it("never lands a line under the wrong gate: another list item resets the gate (round 2 item 6)", () => {
    const parsed = parseNeeds("use_case: x\ngates:\n  - id: a\n    needs: A.\n  - name: not a gate id\n    needs: Wrong.\n");
    expect([...parsed.needs]).toEqual([["a", "A."]]);
  });
  it("shows nothing for a needs value that continues on a deeper line (round 2 item 6)", () => {
    const parsed = parseNeeds("use_case: x\ngates:\n  - id: a\n    needs: First part\n      second part.\n  - id: b\n    needs: B.\n    kind: k\n");
    expect([...parsed.needs]).toEqual([["b", "B."]]);
  });
  it("treats a config over its size cap as not matched (round 2 item 7)", async () => {
    const dir = path.join(await makeHome(), "web");
    await mkdir(path.join(dir, "..", "config", "readiness"), { recursive: true });
    const file = path.join(dir, "..", "config", "readiness", "big.yaml");
    await writeFile(file, "use_case: big\ngates:\n  - id: a\n    needs: A.\n" + "# padding\n".repeat(30_000));
    expect(await readNeedsFor(dir, "readiness/big.yaml")).toBeNull();
    expect(MAX_CONFIG_BYTES).toBe(256 * 1024);
  });
  it("skips a quoted or block value and a gate outside the gates key", () => {
    const parsed = parseNeeds('use_case: x\ngates:\n  - id: a\n    needs: "quoted"\n  - id: b\n    needs: |\n  - id: c\n    needs: Plain.\nother:\n  - id: d\n    needs: Not a gate.\n');
    expect([...parsed.needs]).toEqual([["c", "Plain."]]);
  });
  it("reads a value as the engine does: a trailing comment is not part of it, and text outside its rule is refused", () => {
    const one = (value: string) => [...parseNeeds(`use_case: x\ngates:\n  - id: a\n    needs: ${value}\n`).needs];
    expect(one("Foo. # note")).toEqual([["a", "Foo."]]);
    expect(one("Foo.#not a comment")).toEqual([]);
    expect(one("Has a semicolon; here.")).toEqual([]);
    expect(one("x".repeat(161))).toEqual([]);
    expect(one("x".repeat(160))).toEqual([["a", "x".repeat(160)]]);
  });
  it("holds no second copy in web code", async () => {
    const needs = await readNeeds(WEB);
    const lines = [...needs.values()].flatMap((m) => [...m.values()]);
    const files = sourceFiles().filter((f) => !f.includes(`${path.sep}tests${path.sep}`));
    for (const file of files) {
      const source = read(file);
      for (const line of lines) expect(source.includes(line), `${line} in ${file}`).toBe(false);
    }
  });
  it("holds no banned word and no em dash", async () => {
    const lines = [...(await readNeeds(WEB)).values()].flatMap((m) => [...m.values()]);
    expect(bannedWordsIn(lines.join("\n"))).toEqual([]);
    expect(lines.join("")).not.toContain("\u2014");
  });
});

describe("config text (item 3)", () => {
  it("is checked with the engine's own character set and length", () => {
    const source = read(path.join(REPO, "engine", "src", "prepgate_engine", "readiness", "config.py"));
    const engine = new RegExp(`^${/_TEXT = re\.compile\(r"(.+)"\)/.exec(source)![1]}$`);
    for (const value of ["Credit model", "x".repeat(160), "x".repeat(161), "Semi; colon", "Under: colon", "Ünïcode", "Quote \"x\"", "50% (or less)", "a/b-c'd"]) {
      expect(isConfigText(value), value).toBe(engine.test(value));
    }
  });
});

describe("copy (criterion 14)", () => {
  it("no word of the readiness copy is banned or carries an em dash", async () => {
    const all = [
      ...Object.values(words.VERDICT_WORD),
      ...Object.values(words.PANEL_WORDS),
      words.UNKNOWN_GATE_REASON,
      words.RESTS_ON_DETECTION,
      words.RESTS_ON_ROLES,
      words.NEEDS_STALE,
      words.UNREADABLE_NEXT,
      words.CHECKS_NOTE.join(" "),
      ...(await Promise.all((["defaults", "reviewed"] as const).flatMap((n) => ["credit_model", "rag_llm", "collections_bot"].map((u) => card(n, u))))).map(text),
    ].join("\n");
    expect(bannedWordsIn(all)).toEqual([]);
    expect(all).not.toContain("\u2014");
  });
  it("words the landed row note and the unmatched config sentence as decided (round 2 items 5 and 7)", () => {
    expect(words.INSPECT_ROW_NOTE).toBe("This is Inspect's result, from before Apply. Apply's masking can empty cells, which the readiness page counts.");
    expect(words.NEEDS_STALE).toBe("The readiness config cannot be matched to this run, so the 'what it needs' lines are not shown.");
  });
  it("words the unreadable file and the checks note as decided", () => {
    expect(words.UNREADABLE_NEXT).toBe("Reloading will not help if the file is damaged. The run's other pages still work.");
    expect(words.CHECKS_NOTE.join("")).toBe(
      "These results are from Inspect, before Apply tidied and masked the file. The readiness page shows the pass share after Apply for each check that lost points.",
    );
  });
});
