// @vitest-environment jsdom
import path from "node:path";
import { describe, expect, it } from "vitest";
import { buttonVariants } from "@/components/ui/button";
import { COLOUR_NAMES, COLOURS, contrast, drawnPairs, faintPairs } from "../helpers/contrast";
import { read, REPO, sourceFiles } from "../helpers/source";

// Slice 6, part F (D77). jsdom draws nothing, so axe-core cannot measure colour contrast there.
// This does, over the DESIGN.md colours as the components pair them: 4.5:1 for text (WCAG 2.2 AA).
// The list below is of tokens. Which pairs are really drawn is read from the pages themselves:
// tests/helpers/axe.ts asks `faintPairs` of every page and every open dialog.
// tests/unit/guards.test.ts holds the stylesheet's tokens to DESIGN.md.

/** Where text sits: the page, a card, and a card's row or step while it is hovered, landed on or current. */
const PLACES = ["paper", "surface", "accent-soft"];
/** Each text colour the components use, and every ground it is drawn on. */
const PAIRS: Record<string, string[]> = {
  ink: PLACES,
  "ink-muted": PLACES,
  accent: PLACES,
  pass: PLACES,
  warn: PLACES,
  fail: [...PLACES, "fail-soft"],
  pii: PLACES,
  white: ["accent", "accent-hover"],
};
/** Grounds no text is drawn on: the grey loading blocks, and the shade behind an open dialog. */
const NO_TEXT = ["placeholder", "ink"];

const source = sourceFiles()
  .filter((file) => /[\\/](app|components|lib)[\\/].*\.tsx?$/.test(file))
  .map(read)
  .join("\n");
const used = (kind: "text" | "bg") => [...new Set([...source.matchAll(new RegExp(`(?<![\\w-])${kind}-(${COLOUR_NAMES})(?![\\w-])`, "g"))].map((m) => m[1]!))].sort();

describe("colour contrast (WCAG 2.2 AA, 4.5:1 for text)", () => {
  it.each(Object.entries(PAIRS).flatMap(([text, grounds]) => grounds.map((ground) => [text, ground])))("%s on %s", (text, ground) => {
    expect(contrast(COLOURS.get(text!)!, COLOURS.get(ground!)!)).toBeGreaterThanOrEqual(4.5);
  });

  // A field is marked by its edge alone, so the edge is asked 3:1 (WCAG 1.4.11), against the page and a card.
  it.each(["paper", "surface"])("the edge of a field on %s (3:1)", (ground) => {
    expect(contrast(COLOURS.get("field-border")!, COLOURS.get(ground)!)).toBeGreaterThanOrEqual(3);
  });

  it("no field or outline button in the source is drawn with the faint `rule`, and `field-border` is on nothing else", () => {
    const lines = source.split("\n");
    const fields = lines.filter((line) => /<(input|select|textarea)\b|^const (INPUT|SELECT) =|^ +"h-9 w-full|^ +secondary:/.test(line));
    expect(fields.length).toBeGreaterThan(8);
    expect(fields.filter((line) => /\bborder-rule\b/.test(line))).toEqual([]);
    expect(lines.filter((line) => line.includes("border-field-border") && !fields.includes(line))).toEqual([]);
    expect(lines.filter((line) => line.includes("border-field-border"))).toHaveLength(4);
  });

  it("lists every text colour and every ground the components use, so a new one is measured too", () => {
    expect(used("text")).toEqual(Object.keys(PAIRS).sort());
    expect(used("bg")).toEqual([...new Set([...Object.values(PAIRS).flat(), ...NO_TEXT])].sort());
  });

  it.each(["primary", "secondary", "destructive"] as const)("the %s button's own words, at rest and under the mouse", (variant) => {
    document.body.innerHTML = `<button class="${buttonVariants({ variant })}">Press</button>`;
    expect(drawnPairs(document.body).size).toBeGreaterThan(1);
    expect(faintPairs(document.body)).toEqual([]);
    for (const pair of drawnPairs(document.body)) expect(PAIRS[pair.split(" on ")[0]!]).toContain(pair.split(" on ")[1]);
  });

  it("the pairs are read from what is drawn: inherited, on hover, and in a link", () => {
    document.body.innerHTML = '<div class="bg-accent p-4 text-caption"><p>one</p></div><div class="bg-surface"><p class="text-warn">two</p></div><p class="hover:bg-accent-soft"><a href="/">three</a></p><p>four</p><p class="bg-ink/30 backdrop:bg-ink"></p>';
    expect([...drawnPairs(document.body)].sort()).toEqual(["accent on accent-soft", "accent on paper", "ink on accent", "ink on paper", "warn on surface"]);
    expect(faintPairs(document.body)).toEqual(["contrast: ink on accent is under 4.5:1"]);
  });

  it("no text is made faint: only a control that is off is", () => {
    expect(source.match(/(?<!disabled:)\bopacity-\d+/g) ?? []).toEqual([]);
    expect(source.match(/\btext-[a-z-]+\/\d+/g) ?? []).toEqual([]);
  });

  it("no colour is written by hand where this test cannot see it", () => {
    const byHand = /\b(?:text|bg)-[[(][^\])]*(?:#|--|\b(?:rgb|hsl|oklch|oklab|color)\b)|\b(?:color|background(?:Color)?):\s*["'][#a-z]/g;
    for (const one of ["text-[#777]", "text-[var(--color-rule)]", "bg-[var(--color-rule)]", "text-(--color-rule)", "text-[color:var(--x)]", "text-[rgb(1,2,3)]", 'color: "#777"']) expect(one.match(byHand), one).not.toBeNull();
    for (const one of ["text-[22px]", "text-ink", "bg-surface"]) expect(one.match(byHand), one).toBeNull();
    expect(source.match(byHand) ?? []).toEqual([]);
  });

  it("the focus ring stands out from every ground it is drawn on (3:1)", () => {
    for (const ground of [...PLACES, "fail-soft"]) expect(contrast(COLOURS.get("accent")!, COLOURS.get(ground)!), ground).toBeGreaterThanOrEqual(3);
  });

  it("controls: the measure is right at both ends, and says no to a faint pair", () => {
    expect(contrast("#000000", "#FFFFFF")).toBeCloseTo(21, 5);
    expect(contrast("#777777", "#FFFFFF")).toBeCloseTo(4.48, 2);
    expect(contrast(COLOURS.get("rule")!, "#FFFFFF")).toBeLessThan(3);
    expect(read(path.join(REPO, "DESIGN.md"))).toContain("Text contrast 4.5:1 or better.");
  });
});
