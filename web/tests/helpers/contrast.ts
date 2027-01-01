import path from "node:path";
import { read, WEB } from "./source";

// Colour contrast without a drawn page (D77): the DESIGN.md colours, and which of them a text is
// drawn in and on, read from the class names of what a component drew.

const css = read(path.join(WEB, "app", "globals.css"));
export const COLOURS = new Map([...css.matchAll(/--color-([a-z-]+):\s*(#[0-9A-Fa-f]{6})/g)].map((m) => [m[1]!, m[2]!]));
COLOURS.set("white", "#FFFFFF");
export const COLOUR_NAMES = [...COLOURS.keys()].sort((a, b) => b.length - a.length).join("|");

/** WCAG 2.2 relative luminance and contrast ratio. */
function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r! + 0.7152 * g! + 0.0722 * b!;
}
export function contrast(a: string, b: string): number {
  const [light, dark] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (light! + 0.05) / (dark! + 0.05);
}

/** The colours an element's classes give: its own, and those of a state such as `hover:`. */
function given(element: Element, kind: "text" | "bg") {
  const found = [...(element.getAttribute("class") ?? "").matchAll(new RegExp(`(?:^|\\s)(?!backdrop:)(\\S*:)?${kind}-(${COLOUR_NAMES})(?=\\s|$)`, "g"))];
  return { own: found.filter((m) => !m[1]).map((m) => m[2]!), all: found.map((m) => m[2]!) };
}

/** Every colour of this kind the element can have: its nearest own one, and the states on the way there. */
function reach(element: Element, kind: "text" | "bg", rest: string): string[] {
  const all: string[] = [];
  for (let at: Element | null = element; at !== null; at = at.parentElement) {
    const { own, all: here } = given(at, kind);
    all.push(...here);
    if (own.length > 0) return all;
    // globals.css: a link is in the accent colour unless a class says otherwise.
    if (kind === "text" && at.tagName === "A") return [...all, "accent"];
  }
  return [...all, rest];
}

/** Each pair of colours a text under `root` is drawn in, as "ink on paper". */
export function drawnPairs(root: ParentNode & Node): Set<string> {
  const pairs = new Set<string>();
  const document = root.ownerDocument ?? (root as Document);
  const walker = document.createTreeWalker(root, 4 /* text */);
  while (walker.nextNode()) {
    const element = walker.currentNode.parentElement;
    if (!element || walker.currentNode.textContent!.trim() === "" || element.closest("script, style, title, noscript, template")) continue;
    for (const text of reach(element, "text", "ink")) for (const ground of reach(element, "bg", "paper")) pairs.add(`${text} on ${ground}`);
  }
  return pairs;
}

/** The pairs under 4.5:1 (WCAG 2.2 AA). */
export const faintPairs = (root: ParentNode & Node) =>
  [...drawnPairs(root)].filter((pair) => contrast(...(pair.split(" on ").map((name) => COLOURS.get(name)!) as [string, string])) < 4.5).map((pair) => `contrast: ${pair} is under 4.5:1`);
