import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { REPO } from "../helpers/source";
import { externalLoads, loadsOf, offOrigin } from "../helpers/urls";
import { atWork, rangeFor, type Readings } from "../offline/quiet";
import { checkTryIt, words, type View } from "../offline/try-it";

// The checker that holds docs/try-it.md to a real run (tests/offline), tried on a small document,
// and what the document must say whatever the run shows.

const DOC = `# Try it in 10 minutes

What you see is in **bold**.

## Before you start

Wait for **PrepGate is running.**

## The walk

### 1. Look

Inspect takes about 10 seconds. You see **Columns 42**, and 1,250 rows. The numbers have 12 digits.

### 2. Press

1. Press **Open the review**. The column \`loan_no\` says **Role**.
2. Go back to the run and press **Apply**. You see **Not ready**.
3. Press **Open readiness**. You see **The gates**.

## A shorter walk: what Excel does to a file

This one takes about 3 minutes.

### 3. Again

Go back to the run and press **Open the review**. Press **Go down**, then press **Apply**.

## What to do if

**A port is taken.** Use \`--port 3001\`. A file waits 120 minutes. Wait for **PrepGate is running.**
`;
const page = (path: string, text: string, ...links: [string, string][]): View => ({ path, text, links });
const RUN = "/runs/<run>";
const run = page(RUN, "Columns\n 42 Open the review Open the checks Apply 10 checks", ["Open the review", `${RUN}/review`], ["Open the checks", `${RUN}/checks`]);
const done = page(RUN, "Not ready Open readiness Open the checks", ["Open readiness", `${RUN}/readiness`], ["Open the checks", `${RUN}/checks`]);
const SEEN = { "1": [run, words("1,250 rows, 12 digits")], "2": [page(`${RUN}/review`, "Role loan_no"), run, done, page(`${RUN}/readiness`, "The gates")], "3": [run, page(`${RUN}/review`, "Go down Apply", ["Go down", ""])] };
const SAID = "PrepGate is running. Open http://127.0.0.1:3000";
const TOOK = { "1": { seconds: 11.2, from: 0.5, to: 3 } };

describe("the checker", () => {
  it("passes a document that says what the run showed", () => {
    expect(checkTryIt(DOC, SEEN, SAID, TOOK)).toEqual([]);
  });

  it.each([
    ["a label the run did not show", DOC.replace("**Apply**", "**Go**"), SEEN],
    ["another number in a label", DOC.replace("Columns 42", "Columns 43"), SEEN],
    ["another number in the text", DOC.replace("1,250", "1,251"), SEEN],
    ["a number that is only a part of the one shown", DOC.replace("1,250", "250"), SEEN],
    ["another column", DOC.replace("loan_no", "loan_id"), SEEN],
    ["a label shown at another step only", DOC.replace("**Apply**", "**Columns 43**"), SEEN],
    ["a step the run did not walk", `${DOC}\n### 4. More\n\nText\n`, SEEN],
    ["a step the document left out", DOC, { ...SEEN, "4": [words("x")] }],
    ["a start line that is not said", DOC.replace("is running.", "has started."), SEEN],
    // Fix round 1, item 21: these passed before.
    ["a button of the app that is not on this page", DOC.replace("**Apply**", "**Start Inspect**"), SEEN],
    ["a link that is on the page and leads elsewhere", DOC.replace("**Open readiness**", "**Open the checks**"), SEEN],
    ["a label of a page the person has left", DOC.replace("**The gates**", "**Role**"), SEEN],
    ["a way back that is not said", DOC.replace("Go back to the run and press", "Press"), SEEN],
    ["a way back the run did not take", DOC, { ...SEEN, "2": [SEEN["2"][0]!, SEEN["2"][3]!] }],
    ["a number the page shows of something else", DOC.replace("12 digits", "10 digits"), SEEN],
    ["a time far too short", DOC.replace("10 seconds", "3 seconds"), SEEN],
    ["a time far too long", DOC.replace("10 seconds", "40 seconds"), SEEN],
    // Fix round 2, item 9: what stands outside the steps was not read.
    ["a label nothing shows, in the advice", DOC.replace("A file waits", "You see **hidden (77)**. A file waits"), SEEN],
    ["another number in the advice", DOC.replace("120 minutes", "90 minutes"), SEEN],
    ["another port", DOC.replace("3001", "9999"), SEEN],
    ["a number in a title of the advice", DOC.replace("**A port is taken.**", "**4 ports are taken.**"), SEEN],
    ["the time of another walk", DOC.replace("about 3 minutes", "about 10 minutes"), SEEN],
    ["another time for the whole walk", DOC.replace("in 10 minutes", "in 5 minutes"), SEEN],
    ["a number in a new section", `${DOC}\n## More\n\nIt has 7 parts.\n`, SEEN],
    ["a time of a step that was not timed", DOC.replace("**Not ready**.", "**Not ready**. It takes about 10 seconds."), SEEN],
  ])("finds %s", (_, document, seen) => {
    expect(document === DOC && seen === SEEN).toBe(false);
    expect(checkTryIt(document, seen, SAID, TOOK).length).toBeGreaterThan(0);
  });

  it("does not find two right numbers of one step that are swapped: it says so", () => {
    const swapped = DOC.replace("1,250 rows", "12 rows").replace("12 digits", "1,250 digits");
    expect(checkTryIt(swapped, { ...SEEN, "1": [run, words("1,250 rows, 12 digits, 12 rows, 1,250 digits")] }, SAID, TOOK)).toEqual([]);
    expect(readFileSync(path.join(REPO, "web", "README.md"), "utf8")).toContain("two right numbers swapped");
  });

  it("a time within the stated range passes, however the machine is loaded", () => {
    for (const seconds of [3.4, 10, 19]) expect(checkTryIt(DOC, SEEN, SAID, { "1": { seconds, from: 0.5, to: 3 } })).toEqual([]);
    expect(checkTryIt(DOC, SEEN, SAID, { "1": { seconds: 90, from: 0.1, to: 3 } })).toEqual([]);
  });
});

describe("whether the machine was busy (fix round 2, item 6)", () => {
  const clocks = (busy: number, idle: number) => [{ times: { user: busy, nice: 0, sys: 0, irq: 0, idle } }, { times: { user: 0, nice: 0, sys: busy, irq: 0, idle } }];
  const QUIET: Readings = { idle: [0.6, 0.9], during: [4.9, 3.9], processors: 10, ci: false };
  const said = (seconds: number, readings: Readings) => checkTryIt(DOC, SEEN, SAID, { "1": { seconds, ...rangeFor(readings) } });

  it("counts the processors at work between two readings", () => {
    expect(atWork(clocks(100, 100), clocks(150, 150))).toBe(1);
    expect(atWork(clocks(100, 100), clocks(100, 200))).toBe(0);
    expect(atWork(clocks(100, 100), clocks(200, 100))).toBe(2);
    expect(atWork(clocks(1, 1), clocks(1, 1)), "clocks that stand still say nothing").toBe(2);
  });

  it("on a quiet machine a wrong time is found, too short or too long", () => {
    expect(said(11, QUIET)).toEqual([]);
    expect(said(25.4, QUIET)).not.toEqual([]);
    expect(said(3, QUIET)).not.toEqual([]);
  });

  // Apply took 25.4 seconds beside another suite, the document says 12, and the check failed.
  it.each([
    ["other work before or after a job", { ...QUIET, idle: [0.6, 4.2] }],
    ["other work during a job", { ...QUIET, during: [4.9, 8.3] }],
    ["CI", { ...QUIET, ci: true }],
  ])("%s does not fail a job that took long, and a time far too long is still found", (_, readings) => {
    expect(said(25.4, readings)).toEqual([]);
    expect(said(3, readings)).not.toEqual([]);
  });
});

describe("docs/try-it.md", () => {
  const text = readFileSync(path.join(REPO, "docs", "try-it.md"), "utf8");
  const help = readFileSync(path.join(REPO, "tools", "main.mjs"), "utf8");

  it("says what PrepGate is not, and that the guidance is a draft", () => {
    expect(text).toContain("PrepGate is a pre-flight check, not a certification.");
    expect(text).toContain("That guidance is a draft");
    expect(text).toContain("The data is synthetic.");
  });

  it("has a line to say at every step of the first walk, and no em dash", () => {
    const walk = text.slice(text.indexOf("## The walk"), text.indexOf("## A shorter walk"));
    expect(walk.match(/^### /gm)!.length).toBe(11);
    expect(walk.split(/^### /m).slice(1, -1).filter((step) => !/^Say: "/m.test(step))).toEqual([]);
    expect(text).not.toMatch(/[\u2013\u2014]/);
  });

  it("covers what goes wrong, with the options and the limit the code has", () => {
    for (const title of ["**A port is taken.**", "**The page does not open at all.**", "**PrepGate says that an earlier start was ended by force.**", "**The page says the engine is not running.**", "**The run expired.**"]) expect(text).toContain(title);
    for (const flag of ["--port 3001", "--engine-port 8788"]) {
      expect(text).toContain(flag);
      expect(help).toContain(flag);
    }
    const minutes = /idle_limit_minutes: (\d+)/.exec(readFileSync(path.join(REPO, "config", "retention", "raw_file.yaml"), "utf8"))![1];
    expect(text).toContain(`waits ${minutes} minutes without Apply`);
  });
});

it("the precision of Aadhaar marks in text is one figure, here and in engine/README.md", () => {
  // ./prepgate proof rounds down, and the walk test holds the document to what it prints.
  const percent = Math.floor((40 / 140) * 100);
  expect(readFileSync(path.join(REPO, "docs", "try-it.md"), "utf8")).toContain(`**${percent}%** of these marks`);
  expect(readFileSync(path.join(REPO, "engine", "README.md"), "utf8")).toContain(`0.${percent} on the demo tape (40 of 140 marks`);
});

describe("addresses a page names", () => {
  const base = "http://127.0.0.1:3000";
  it.each([
    ['<link rel="preload" href="https://fonts.example/a.woff2">', null],
    ["<img src='//cdn.example/x.png'>", null],
    ['<img srcset="/a.png 1x, https://cdn.example/b.png 2x">', null],
    ['<script src="http://127.0.0.1:4000/x.js"></script>', null],
    ['<a href="mailto:someone@example.org">x</a>', null],
    ["<p>ok</p>", "<https://fonts.example/a.woff2>; rel=preload"],
  ])("another host is found in %s", (html, link) => {
    expect(offOrigin(html, link, base)).toHaveLength(1);
  });

  it("the page's own addresses pass, and text is not an address", () => {
    const html = '<a href="/runs">x</a><script src="/_next/a.js">var a = "<img src=\\"https://x.example\\">"</script><a href="#top">t</a><p>src="https://x.example"</p>';
    expect(offOrigin(html, "</_next/static/a.woff2>; rel=preload", base)).toEqual([]);
    expect(loadsOf(html, "</_next/static/a.woff2>; rel=preload")).toEqual(["/runs", "/_next/a.js", "#top", "/_next/static/a.woff2"]);
    expect(externalLoads('<img src="https://x.example/a.png">')).toHaveLength(1);
  });
});
