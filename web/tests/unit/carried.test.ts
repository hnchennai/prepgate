import { createHash } from "node:crypto";
import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { read, rel, REPO, sourceFiles, WEB } from "../helpers/source";

// Items carried into slice 2b from the 0b reviews ("Carried into 2b").

const FONTS = path.join(WEB, "app", "fonts");
const sha256 = (file: string) => createHash("sha256").update(readFileSync(file)).digest("hex");

describe("D48: Inter Medium (500) is bundled, not drawn with Regular", () => {
  const fontsTs = read(path.join(WEB, "app", "fonts.ts"));

  it("the web app holds Inter-Medium.ttf", () => {
    expect(readdirSync(FONTS)).toContain("Inter-Medium.ttf");
  });

  it("registers Inter Medium at weight 500, and Regular at 400 only", () => {
    expect(fontsTs).toMatch(/path: "\.\/fonts\/Inter-Medium\.ttf", weight: "500"/);
    expect(fontsTs).toMatch(/path: "\.\/fonts\/Inter-Regular\.ttf", weight: "400"/);
  });

  it("every font file in app/fonts matches the SHA-256 that SOURCES.txt states", () => {
    const sources = read(path.join(FONTS, "SOURCES.txt"));
    const fonts = readdirSync(FONTS).filter((f) => f.endsWith(".ttf"));
    expect(fonts).toHaveLength(4);
    for (const font of fonts) {
      expect(sources, font).toMatch(new RegExp(`${sha256(path.join(FONTS, font))}\\s+${font.replace(".", "\\.")}`));
    }
  });

  it("the pack's font record names Inter Medium's SHA-256 too, without adding it to the pack", () => {
    const engineFonts = path.join(REPO, "engine", "src", "prepgate_engine", "pack", "fonts");
    expect(read(path.join(engineFonts, "SOURCES.txt"))).toContain(sha256(path.join(FONTS, "Inter-Medium.ttf")));
    expect(readdirSync(engineFonts)).not.toContain("Inter-Medium.ttf");
  });
});

describe("Running and Next have different icons (0b review)", () => {
  const stepStatus = read(path.join(WEB, "components", "step-status.tsx"));
  const iconOf = (status: string) => new RegExp(`\\b${status}: \\{ Icon: (\\w+)`).exec(stepStatus)?.[1];

  it("gives each a distinct icon", () => {
    expect(iconOf("running")).toBeDefined();
    expect(iconOf("next")).toBeDefined();
    expect(iconOf("running")).not.toBe(iconOf("next"));
  });
});

describe("a sticky table header sticks (0b review)", () => {
  // A wrapper with overflow-x-auto is a scroll box that never scrolls up and down, so a sticky
  // header inside it sticks to nothing. Tables scroll inside TableScroll, which scrolls both ways.
  const SCROLL = path.join(WEB, "components", "table-scroll.tsx");
  // A sticky bar in a file with no table (the review's status bar, 3b-2) is not a table header.
  const isTable = (text: string) => /<table\b|<StickyTh\b|<Th\b/.test(text);
  const withSticky = sourceFiles().filter((f) => f.endsWith(".tsx") && f !== SCROLL && /\bsticky top-0\b|<StickyTh\b/.test(read(f)) && isTable(read(f)));

  it("finds the tables with a sticky header", () => {
    expect(withSticky.map(rel)).toContain("app/page.tsx");
  });

  it("leaves out only sticky files with no table in them", () => {
    const all = sourceFiles().filter((f) => f.endsWith(".tsx") && f !== SCROLL && /\bsticky top-0\b|<StickyTh\b/.test(read(f)));
    expect(all.filter((f) => !withSticky.includes(f)).map(rel)).toEqual(["app/runs/[runId]/review/review-screen.tsx"]);
  });

  it.each(withSticky.map((f) => [rel(f)]))("%s puts its table inside TableScroll, not overflow-x-auto", (file) => {
    const text = read(path.join(WEB, file));
    expect(text).not.toMatch(/overflow-x-auto/);
    expect(text).toMatch(/<TableScroll\b/);
  });

  it("TableScroll scrolls both ways inside a bounded height", () => {
    const scroll = read(SCROLL);
    expect(scroll).toMatch(/\boverflow-auto\b/);
    expect(scroll).toMatch(/\bmax-h-\[/);
  });
});
