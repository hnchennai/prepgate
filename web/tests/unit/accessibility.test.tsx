// @vitest-environment jsdom
import { createElement, type ReactNode } from "react";
import { act } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { RunActionProblem } from "@/app/runs/[runId]/actions";
import type { UploadProblem } from "@/app/upload/actions";
import { checkElement, checkPage } from "../helpers/axe";
import { read, rel, sourceFiles } from "../helpers/source";
import { render, type Rendered } from "../helpers/render";

// Slice 6, part F (D77): the states a request to the built app cannot reach. The pages themselves
// are in tests/built/every-page.test.ts, and the review screen, the sample form and the engine line
// are checked in their own tests, in whatever state each test ends in.
// And the keyboard: where the focus is after each press, from the upload to the download.

vi.mock("next/navigation", () => ({ unstable_rethrow: () => {} }));
vi.mock("@/app/fonts", () => ({ inter: { variable: "font-inter" }, plexMono: { variable: "font-plex-mono" } }));
const uploadAndInspect = vi.hoisted(() => vi.fn<() => Promise<UploadProblem>>());
vi.mock("@/app/upload/actions", () => ({ uploadAndInspect }));
const refused = vi.hoisted(() => vi.fn<() => Promise<RunActionProblem>>());
vi.mock("@/app/runs/[runId]/actions", () => ({ startInspect: refused, cancelJob: refused, deleteRun: refused }));
HTMLDialogElement.prototype.showModal ??= function (this: HTMLDialogElement) {
  this.setAttribute("open", "");
};
HTMLDialogElement.prototype.close ??= function (this: HTMLDialogElement) {
  this.removeAttribute("open");
};

const { default: GlobalError } = await import("@/app/global-error");
const { UploadForm } = await import("@/app/upload/upload-form");
const { StartInspect, PickSheet, CancelJob, DeleteRun } = await import("@/app/runs/[runId]/run-controls");
const RUN = "9a8b7c6d5e4f30211203f4e5d6c7b8a9";

let view: Rendered | undefined;
beforeEach(() => {
  uploadAndInspect.mockReset();
  refused.mockReset().mockResolvedValue({ what: "The engine is working on this run.", next: "Try again in a moment." });
});
afterEach(async () => {
  const found = view ? await checkElement(view.container) : [];
  view?.unmount();
  view = undefined;
  expect(found).toEqual([]);
});
const show = async (node: ReactNode) => (view = await render(node)).container;
const nameOf = (b: Element) => (b.querySelector("[data-slot='label-visible']")?.textContent ?? b.textContent ?? "").trim();
const buttons = (name: string) => [...view!.container.querySelectorAll("button")].filter((b) => nameOf(b) === name);
const press = async (button: HTMLButtonElement) => {
  button.focus();
  await act(async () => button.click());
};

describe("loading pages", () => {
  const pages = sourceFiles().filter((file) => /[\\/]loading\.tsx$/.test(file));
  it("there is one for each route", () => expect(pages.length).toBe(7));

  it.each(pages.map((file) => [rel(file), file]))("%s is announced once, and draws nothing else to a reader", async (_name, file) => {
    const { default: Loading } = (await import(/* @vite-ignore */ file)) as { default: () => ReactNode };
    const container = await show(createElement(Loading));
    expect(container.querySelectorAll("[role='status']").length).toBe(1);
    expect(container.querySelector("[role='status']")!.textContent).toMatch(/^Loading .+\.$/);
  });
});

it("the page for an error in the layout itself is a whole page, with a title and a language", async () => {
  const html = `<!doctype html>${renderToStaticMarkup(<GlobalError error={null} retry={() => {}} reset={() => {}} />)}`;
  expect((await checkPage(html, "http://127.0.0.1/")).problems).toEqual([]);
});

describe("the upload form", () => {
  it("every field wrong at once: each error is tied to its field, and the focus is on the first", async () => {
    const container = await show(<UploadForm />);
    for (const box of container.querySelectorAll<HTMLInputElement>("[name='use_cases']")) await act(async () => box.click());
    await act(async () => void (container.querySelector<HTMLInputElement>("[name='outcome_column']")!.value = "x"));
    await press(buttons("Upload and inspect")[0]!);
    const wrong = [...container.querySelectorAll("[aria-invalid='true']")];
    expect(wrong.length).toBe(7);
    for (const field of wrong) {
      const describedBy = field.getAttribute("aria-describedby") ?? field.closest("fieldset")!.getAttribute("aria-describedby")!;
      expect(document.getElementById(describedBy)?.textContent, field.getAttribute("name") ?? "file").toMatch(/\.$/);
    }
    expect(document.activeElement).toBe(wrong[0]);
    expect(nameOf(document.activeElement!)).toBe("Choose a file");
  });
});

describe("the run page's presses", () => {
  it.each([
    ["Start Inspect", <StartInspect key="s" runId={RUN} />],
    ["Inspect this sheet", <PickSheet key="p" runId={RUN} sheets={[{ index: 1, name: "Loans", hidden: false }]} chosen={1} />],
  ] as const)("%s refused: the answer is announced and the button keeps the focus", async (name, node) => {
    const container = await show(node);
    await press(buttons(name)[0]!);
    expect(container.querySelector("[role='alert']")!.textContent).toContain("The engine is working on this run.");
    expect(document.activeElement).toBe(buttons(name)[0]);
  });

  // Fix round 1, item 15. A screen reader says an alert when it is put on the page, not when it stays.
  it.each([
    ["Start Inspect", 1, <StartInspect key="s" runId={RUN} />],
    ["Inspect this sheet", 1, <PickSheet key="p" runId={RUN} sheets={[{ index: 1, name: "Loans", hidden: false }]} chosen={1} />],
    ["Cancel Inspect", 2, <CancelJob key="c" runId={RUN} job="inspect" />],
    ["Delete this run", 2, <DeleteRun key="d" runId={RUN} />],
    ["Upload and inspect", 1, <UploadForm key="u" samples={[{ word: "nbfc", size: 1, asOf: "2026-10-31", outcomeColumn: "a", outcomeMeaning: "converted" }]} />],
  ] as const)("%s refused twice in the same words: the answer goes at the second press, and comes back", async (name, presses, node) => {
    uploadAndInspect.mockResolvedValue({ kind: "refused", reason: "engine_down", message: "The engine is not running, so nothing was stored." });
    const container = await show(node);
    await act(async () => container.querySelector<HTMLInputElement>("input[value='nbfc']")?.click());
    const pressAll = async () => {
      for (let i = 0; i < presses; i++) await press(buttons(name)[i]!);
    };
    const alert = () => container.querySelector("[role='alert']");
    await pressAll();
    const first = alert()!;
    expect(first).not.toBeNull();
    let answer!: () => void;
    refused.mockReturnValue(new Promise((resolve) => (answer = () => resolve({ what: "The engine is working on this run.", next: "Try again in a moment." }))));
    if (name.startsWith("Upload")) uploadAndInspect.mockReturnValue(new Promise((resolve) => (answer = () => resolve({ kind: "refused", reason: "engine_down", message: "The engine is not running, so nothing was stored." }))));
    await pressAll();
    expect(alert()).toBeNull();
    await act(async () => answer());
    expect(alert()!.textContent).toBe(first.textContent);
    expect(alert()).not.toBe(first);
  });

  it.each([
    ["Cancel Inspect", "Keep running", <CancelJob key="c" runId={RUN} job="inspect" />],
    ["Delete this run", "Keep the run", <DeleteRun key="d" runId={RUN} />],
  ] as const)("%s: a dialog with a name and a description, open and while it sends", async (name, keep, node) => {
    let answer!: (problem: RunActionProblem) => void;
    refused.mockReturnValue(new Promise((resolve) => (answer = resolve)));
    const container = await show(node);
    const dialog = container.querySelector("dialog")!;
    await press(buttons(name)[0]!);
    expect(dialog.open).toBe(true);
    expect(await checkElement(container)).toEqual([]);
    // The safe choice comes first, so a press of Enter in a browser keeps things as they are.
    expect(nameOf(dialog.querySelector("button")!)).toBe(keep);
    await act(async () => buttons(name)[1]!.click());
    expect(dialog.querySelector("[aria-busy='true']")).not.toBeNull();
    expect(await checkElement(container)).toEqual([]);
    await act(async () => answer({ what: "The engine is working on this run.", next: "Try again in a moment." }));
    expect(dialog.open).toBe(false);
  });
});

it("no element is put ahead of the others in the Tab order", () => {
  const found = sourceFiles()
    .filter((file) => /[\\/](app|components)[\\/].*\.tsx$/.test(file))
    .flatMap((file) => [...read(file).matchAll(/tabIndex=\{?"?(-?\d+)/g)].map((m) => `${rel(file)} ${m[1]}`));
  // 0 on a table that scrolls. -1 on a place the focus is moved to, and on the file input that
  // "Choose a file" stands for.
  expect(new Set(found.map((f) => f.split(" ").at(-1)))).toEqual(new Set(["-1", "0"]));
});
