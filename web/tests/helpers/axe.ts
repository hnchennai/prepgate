import axe, { type AxeResults } from "axe-core";
import { JSDOM, VirtualConsole } from "jsdom";
import { faintPairs } from "./contrast";

/**
 * Accessibility checks (spec D77). axe-core is a test tool only: tests/built/bundle.test.ts keeps it
 * out of the client bundle.
 *
 * Two rules that ask for WCAG 2.2 AA are off, for want of a drawn page:
 * - `color-contrast` needs pixels, which jsdom does not have. `faintPairs` below reads the pairs of
 *   colours from the class names instead, and tests/unit/contrast.test.ts measures the colours.
 * - `target-size` needs each control's width and place. In jsdom all are 0, so every page would pass.
 *   axe-core has it off by itself; it is named here so that nobody thinks it is checked. Nothing
 *   here measures the size of a control.
 */
export const RULES_OFF = ["color-contrast", "target-size"] as const;
const OPTIONS = { rules: Object.fromEntries(RULES_OFF.map((id) => [id, { enabled: false }])) };

/**
 * Rules axe may leave open ("incomplete") for want of a layout. An open rule that is not named here
 * fails like a broken one, so nothing is left open unseen.
 */
export const LEFT_OPEN: readonly string[] = [];

/** jsdom has no layout, so no element is at any point. Without this, two whole-page rules stop with an error. */
function noLayout(document: Document) {
  (document as { elementFromPoint: unknown }).elementFromPoint ??= () => null;
}

function problems(results: Pick<AxeResults, "violations" | "incomplete">): string[] {
  const line = (kind: string) => (rule: AxeResults["violations"][number]) =>
    rule.nodes.map((node) => `${kind} ${rule.id}: ${rule.help} at ${node.target.join(" ")}`);
  return [...results.violations.flatMap(line("broken")), ...results.incomplete.filter((rule) => !LEFT_OPEN.includes(rule.id)).flatMap(line("open"))];
}

/** axe-core asks a name of `role="dialog"`, and not of the `<dialog>` element. This asks both, and what it is for. */
function namelessDialogs(root: ParentNode, document: Document): string[] {
  const words = (dialog: Element, by: string) => document.getElementById(dialog.getAttribute(by) ?? "")?.textContent?.trim() ?? "";
  return [...root.querySelectorAll("dialog")].flatMap((dialog) => ["aria-labelledby", "aria-describedby"].filter((by) => words(dialog, by) === "").map((by) => `dialog: no words from ${by}`));
}

/** What axe-core has no rule for, or leaves to the author, and this app promises. */
function ownRules(root: ParentNode & Node, document: Document): string[] {
  const each = (selector: string, ok: (element: Element) => boolean, what: string) => [...root.querySelectorAll(selector)].filter((element) => !ok(element)).map(() => what);
  const all = [...root.querySelectorAll("*")];
  return [
    ...namelessDialogs(root, document),
    // A place that scrolls by itself: the keyboard must reach it, and a screen reader must say what it is.
    ...all
      .filter((element) => /(^|[\s:])overflow(-[xy])?-(auto|scroll)(\s|$)/.test(element.getAttribute("class") ?? ""))
      .filter((element) => element.getAttribute("role") !== "region" || !element.getAttribute("aria-label")?.trim() || element.getAttribute("tabindex") !== "0")
      .map(() => "scroll: a place that scrolls needs role=region, a name and tabindex=0"),
    ...each("thead th", (th) => th.getAttribute("scope") === "col", "table: a column header without scope=col"),
    ...each("tbody th", (th) => th.getAttribute("scope") === "row", "table: a row header without scope=row"),
    // The browser gives the focus to the first control, or to the one marked autofocus: the safe one.
    ...each("dialog", (dialog) => dialog.querySelector("a[href], button, input, select, textarea, [tabindex]")?.closest("form[method=dialog]") != null, "dialog: its first control is not the one that keeps things as they are"),
    // Its edge is all that marks a field, so it is drawn in the token made for that (DESIGN.md section 2).
    ...each(
      "input:not([type=checkbox], [type=radio], [type=hidden], [type=file]), select, textarea, button",
      (control) => /(^|\s)border-(field-border|accent|fail)(\s|$)/.test(control.getAttribute("class") ?? ""),
      "field: its edge is not drawn in field-border",
    ),
    ...faintPairs(root),
  ];
}

/** Checks a whole served page. Its inline scripts run, so what Next.js streams late is in place. */
export async function checkPage(html: string, url: string, prepare: (document: Document) => void = () => {}): Promise<{ problems: string[]; rules: number }> {
  const dom = new JSDOM(html, { url, pretendToBeVisual: true, runScripts: "dangerously", virtualConsole: new VirtualConsole() });
  try {
    await new Promise((resolve) => setTimeout(resolve, 50));
    noLayout(dom.window.document);
    prepare(dom.window.document);
    const inside = dom.window as unknown as { eval(source: string): void; axe: typeof axe };
    inside.eval(axe.source);
    const results = await inside.axe.run(dom.window.document, OPTIONS);
    return { problems: [...problems(results), ...ownRules(dom.window.document, dom.window.document)], rules: results.passes.length };
  } finally {
    dom.window.close();
  }
}

/** Checks what a component drew, in the present jsdom document. Whole-page rules are left to `checkPage`. */
export async function checkElement(element: Element): Promise<string[]> {
  noLayout(element.ownerDocument);
  return [...problems(await axe.run(element, OPTIONS)), ...ownRules(element, element.ownerDocument)];
}
