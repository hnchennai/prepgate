import { readFileSync } from "node:fs";
import path from "node:path";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { ResultsPanel } from "@/app/runs/[runId]/results-panel";
import type { Downloads } from "@/lib/downloads";
import { parseScores, type ScoresRead } from "@/lib/readiness-view";
import { PANEL_WORDS } from "@/lib/readiness-words";
import { bannedWordsIn } from "../helpers/banned";
import { RUN_A } from "../helpers/fixtures";
import { WEB } from "../helpers/source";

// Slice 5b, criteria 1, 2 and 6: one panel holds the downloads and each use case's verdict.

const SCORES: ScoresRead = {
  kind: "ok",
  scores: parseScores(JSON.parse(readFileSync(path.join(WEB, "tests", "fixtures", "readiness", "defaults", "scores.json"), "utf8")))!,
};
const BOTH: Downloads = { pack: 134_711, masked: { format: "CSV", size: 37_097_706 } };
const render = (downloads: Downloads = BOTH, read: ScoresRead = SCORES) => renderToStaticMarkup(<ResultsPanel runId={RUN_A} downloads={downloads} read={read} />);
const text = (html: string) => html.replace(/<[^>]+>/g, " ").replace(/&#x27;/g, "'").replace(/\s+/g, " ").trim();
const links = (html: string) => [...html.matchAll(/<a [^>]*>/g)].map((m) => m[0]);

describe("the downloads panel", () => {
  it("offers both files by name, format and size", () => {
    const html = render();
    expect(text(html)).toContain("Evidence pack (PDF) 132 KB");
    expect(text(html)).toContain("Masked file (CSV) 35.4 MB");
    expect(text(render({ ...BOTH, masked: { format: "XLSX", size: 512 } }))).toContain("Masked file (XLSX) 512 bytes");
  });

  it("criterion 6: each is a plain link styled as a button, to the fixed word; one is primary", () => {
    const html = render();
    const [pack, masked] = links(html).filter((a) => a.includes("/download/"));
    expect(pack).toContain(`href="/runs/${RUN_A}/download/pack"`);
    expect(masked).toContain(`href="/runs/${RUN_A}/download/masked"`);
    for (const link of [pack!, masked!]) {
      expect(link).toContain('data-slot="button"');
      // With `download` on the link, a refusal page would be saved as if it were the file.
      expect(link).not.toMatch(/ download[ =>]/);
    }
    expect(links(html).filter((a) => a.includes("bg-accent"))).toEqual([pack]);
    expect(html).not.toContain("<button");
  });

  it("criterion 2 (D72): every verdict once, with its word, and the outreach mark on the result that has it", () => {
    const html = render();
    const lines = [...html.matchAll(/<li [^>]*data-testid="readiness-line" data-use-case="([a-z_]+)"[\s\S]*?<\/li>/g)].map((m) => [m[1], text(m[0])]);
    expect(lines).toEqual([
      ["credit_model", "Credit model: Not ready"],
      ["rag_llm", expect.stringMatching(/: (Ready|Ready with fixes|Not ready)$/)],
      ["collections_bot", "Collections bot: Ready The masked file is not for live outreach."],
    ]);
    expect(html.split('data-testid="verdict"').length - 1).toBe(3);
  });

  it.each(["missing", "unreadable"] as const)("scores.json %s: the downloads stay, and the fixed sentence stands for the verdicts", (kind) => {
    const html = render(BOTH, { kind });
    expect(text(html)).toContain(PANEL_WORDS.unreadable);
    expect(links(html).filter((a) => a.includes("/download/"))).toHaveLength(2);
    expect(html).not.toContain('data-testid="verdict"');
  });

  it("a file that is not there has no link, and is said", () => {
    const html = render({ pack: null, masked: null });
    expect(links(html).filter((a) => a.includes("/download/"))).toEqual([]);
    expect(text(html)).toContain("The evidence pack is not in this run's folder.");
    expect(text(html)).toContain("The masked file is not in this run's folder.");
  });

  it("uses no banned word and no em dash", () => {
    for (const html of [render(), render({ pack: null, masked: null }, { kind: "unreadable" })]) {
      expect(bannedWordsIn(html)).toEqual([]);
      expect(html).not.toContain("\u2014");
    }
  });
});
