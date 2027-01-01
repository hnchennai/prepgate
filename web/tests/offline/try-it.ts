import path from "node:path";
import { read, REPO, WEB } from "../helpers/source";

// Holds docs/try-it.md to a real run, by walking the document over the pages the run opened.
// What is in **bold** is what a person presses or sees: it must be on the page they are on at that
// point. They come to another page by a press: a link must lead to a page the step opened, and a
// button, "back to the run", or the terminal may.
// A number outside bold must be in what the step showed, together with the word after it. That is all it
// holds: two right numbers of one step, swapped, pass, and so does a sentence that says a right number of
// the wrong thing. A person reads the document for that.
// What stands outside the steps shows no page. Its numbers are in a short list here, by section.

/** A page as it was shown, or the words of something that is no page: the terminal, the pack. */
export interface View {
  /** The address, with every run id as <run>. Empty when it is no page. */
  path: string;
  text: string;
  /** Each link on it: its words and where it goes. */
  links: readonly (readonly [string, string])[];
}
export const words = (text: string): View => ({ path: "", text, links: [] });
export const placeOf = (address: string) => address.replace(/[?#;].*$/, "").replace(/[0-9a-f]{32}/, "<run>");

/** How long a step took here, and the shares of it the document may say, from and to. */
export interface Timing {
  seconds: number;
  from: number;
  to: number;
}

/** Words the browser puts on the page after a press, so no served page holds them: the step, and the file they are in. */
const AFTER_A_PRESS: Record<string, Record<string, string>> = {
  "6": { "All changes saved.": "app/runs/[runId]/review/review-screen.tsx" },
};

/** The numbers a section outside the steps may say, and what it may have in bold beside the titles of its
 * paragraphs and what the start command says. No run can show these: each has its reason. */
const OUTSIDE: Record<string, { numbers: string[]; bold: string[] }> = {
  // The time of the whole walk, by hand, and the month of the RBI guidance.
  "": { numbers: ["10 minutes", "2026"], bold: ["bold"] },
  "A shorter walk: what Excel does to a file": { numbers: ["3 minutes"], bold: [] },
  // Two ports of tools/main.mjs (tests/unit/try-it.test.ts), and the engine's own limit.
  "What to do if": { numbers: ["3001", "8788", `${/idle_limit_minutes: (\d+)/.exec(read(path.join(REPO, "config", "retention", "raw_file.yaml")))![1]} minutes`], bold: [] },
};
const NUMBER = /(\babout )?(?<![\d,.])(\d[\d,.]*(?:E\+\d+)?)(?: ([A-Za-z]+))?/g;

const squash = (text: string) => text.replace(/\s+/g, " ");
const escaped = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

export function checkTryIt(document: string, seen: Readonly<Record<string, readonly View[]>>, said: string, timings: Readonly<Record<string, Timing>>): string[] {
  const wrong: string[] = [];
  const steps = document
    .split(/^### (?=\d+\. )/m)
    .slice(1)
    .map((part) => ({ number: /^\d+/.exec(part)![0], body: part.slice(part.indexOf("\n")).split(/^## /m)[0]! }));
  if (steps.map((s) => s.number).join() !== Object.keys(seen).sort((a, b) => Number(a) - Number(b)).join()) wrong.push(`The steps are ${steps.map((s) => s.number).join()}, and the run has ${Object.keys(seen).join()}.`);

  for (const part of document.replace(/^### \d+\. [\s\S]*?(?=^### |^## |(?![\s\S]))/gm, "").split(/^## /m)) {
    const title = part === document.split(/^## /m)[0] ? "" : part.slice(0, part.indexOf("\n"));
    if (title === "Before you start") continue; // Read as step 0, against what the start command says.
    const may = OUTSIDE[title] ?? { numbers: [], bold: [] };
    const named = title === "" ? "The top" : `"${title}"`;
    for (const { 1: label, index } of part.matchAll(/\*\*([^*]+)\*\*/g)) {
      const heads = part[index - 1] === "\n" && label!.endsWith(".");
      if (!heads && !may.bold.includes(label!) && !squash(said).includes(label!)) wrong.push(`${named} has "${label}" in bold, and nothing shows it.`);
    }
    for (const [, , n, word] of part.replace(/https?:\/\/\S+/g, "").matchAll(NUMBER)) {
      const value = n!.replace(/[.,]+$/, "");
      const phrase = word === undefined || value !== n ? value : `${value} ${word}`;
      if (!may.numbers.includes(phrase)) wrong.push(`${named} has the number ${phrase}, and it is not one of those it may say.`);
    }
  }

  /** The page a person is on. It stays when a step ends. */
  let on: View = words(said);
  /** A button was pressed here, so the next words may be on another page. */
  let pressed = true;
  for (const { number, body } of [{ number: "0", body: /^## Before you start$([\s\S]*?)^## /m.exec(document)?.[1] ?? "" }, ...steps]) {
    const views = number === "0" ? [words(said)] : (seen[number] ?? []);
    const prose = body.replace(/^```[\s\S]*?^```$/gm, "");
    let next = 0; // The first view of this step that is still ahead.
    const go = (to: number) => {
      on = views[to]!;
      next = to + 1;
      pressed = false;
    };
    const ahead = (ok: (view: View) => boolean) => views.findIndex((view, i) => i >= next && ok(view));
    for (const found of prose.matchAll(/\*\*([^*]+)\*\*|back to the run\b/g)) {
      const [token, label] = found;
      if (label === undefined) {
        const run = ahead((view) => view.path === "/runs/<run>");
        if (run === -1) wrong.push(`Step ${number} says "${token}", and the step did not open it.`);
        else go(run);
        continue;
      }
      const has = (view: View) => squash(view.text).includes(label);
      if (!has(on)) {
        const later = ahead((view) => has(view) && (pressed || view.path === "" || view.path === on.path));
        if (later !== -1) go(later);
        else {
          const file = AFTER_A_PRESS[number]?.[label];
          if (file === undefined || !read(path.join(WEB, file)).includes(label)) wrong.push(`Step ${number} says "${label}", and it was not on the page.`);
          continue;
        }
      }
      if (!/\b([Pp]ress|then) $/.test(prose.slice(0, found.index))) continue;
      const to = on.links.find(([text]) => text === label)?.[1];
      if (to === "") continue; // A place on the same page.
      if (to === undefined || to.includes("/download/")) {
        pressed = true;
        continue;
      }
      const target = ahead((view) => view.path === to);
      if (target === -1) wrong.push(`Step ${number} says to press "${label}", and it leads to ${to}, which the step did not open.`);
      else go(target);
    }

    const shown = squash(views.map((view) => view.text).join("\n"));
    const rest = prose.replace(/\*\*[^*]+\*\*/g, "").replace(/https?:\/\/\S+/g, "").replace(/^\d+\. /gm, "");
    for (const [, about, n, word] of rest.matchAll(NUMBER)) {
      const value = n!.replace(/[.,]+$/, "");
      if (about && word === "seconds") {
        const timing = timings[number];
        if (timing === undefined || Number(value) < timing.seconds * timing.from || Number(value) > timing.seconds * timing.to) wrong.push(`Step ${number} says ${value} seconds, and the run took ${timing?.seconds.toFixed(1)}.`);
      } else if (!new RegExp(`(?<![\\d,.])${escaped(word === undefined || value !== n ? value : `${value} ${word}`)}(?![\\d]|[,.]\\d)`).test(shown)) wrong.push(`Step ${number} has the number ${value}, and the run did not show it.`);
    }
    for (const [, name] of prose.matchAll(/`([A-Za-z][A-Za-z_]+_[A-Za-z_]+)`/g)) if (!shown.includes(name!)) wrong.push(`Step ${number} names the column ${name}, and the run did not show it.`);
  }
  return wrong;
}
