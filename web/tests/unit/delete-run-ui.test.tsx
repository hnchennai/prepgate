// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DeleteRun } from "@/app/runs/[runId]/run-controls";
import { checkElement } from "../helpers/axe";
import { bannedWordsIn } from "../helpers/banned";

// Slice 5b, criterion 14: the delete button, its dialog, and what a refusal shows.

vi.mock("next/navigation", () => ({ unstable_rethrow: () => {} }));
const deleteRun = vi.fn(async () => ({ what: "The engine is working on this run.", next: "Try again in a moment." }));
vi.mock("@/app/runs/[runId]/actions", () => ({ deleteRun: (...a: unknown[]) => deleteRun(...(a as [])) }));
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
HTMLDialogElement.prototype.showModal ??= function (this: HTMLDialogElement) {
  this.setAttribute("open", "");
};
HTMLDialogElement.prototype.close ??= function (this: HTMLDialogElement) {
  this.removeAttribute("open");
};

const RUN = "9a8b7c6d5e4f30211203f4e5d6c7b8a9";
let container: HTMLDivElement;
let root: Root;
beforeEach(async () => {
  container = document.body.appendChild(document.createElement("div"));
  root = createRoot(container);
  deleteRun.mockClear();
  await act(async () => root.render(<DeleteRun runId={RUN} />));
});
// D77: whatever state a test ends in, axe-core finds nothing wrong with it.
afterEach(async () => {
  const found = await checkElement(container);
  act(() => root.unmount());
  container.remove();
  expect(found).toEqual([]);
});
const nameOf = (b: Element) => (b.querySelector("[data-slot='label-visible']")?.textContent ?? b.textContent ?? "").trim();
const buttons = (name: string) => [...container.querySelectorAll("button")].filter((b) => nameOf(b) === name);

describe("the delete dialog", () => {
  it("says what goes, that copies stay, that it cannot be undone, and what is kept", async () => {
    const dialog = container.querySelector("dialog")!;
    expect(dialog.open).toBe(false);
    await act(async () => buttons("Delete this run")[0]!.click());
    expect(dialog.open).toBe(true);
    const text = dialog.textContent!;
    for (const words of ["details", "results", "review", "masked file", "evidence pack", "uploaded file", "Copies you have downloaded stay where you saved them.", "This cannot be undone."]) expect(text).toContain(words);
    expect(bannedWordsIn(text)).toEqual([]);
    expect(text).not.toContain("\u2014");
    expect(buttons("Delete this run")[0]!.className).toContain("border-fail");
  });

  it("Keep the run makes no call; two presses of confirm make one, and a refusal is shown", async () => {
    await act(async () => buttons("Delete this run")[0]!.click());
    await act(async () => buttons("Keep the run")[0]!.click());
    expect(deleteRun).not.toHaveBeenCalled();
    const confirm = buttons("Delete this run")[1]!;
    await act(async () => {
      confirm.click();
      confirm.click();
    });
    expect(deleteRun).toHaveBeenCalledTimes(1);
    expect(deleteRun).toHaveBeenCalledWith(RUN);
    expect(container.querySelector("[role='alert']")!.textContent).toContain("The engine is working on this run.");
  });
});
