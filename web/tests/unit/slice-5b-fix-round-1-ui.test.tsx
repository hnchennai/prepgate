// @vitest-environment jsdom
import { act } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RawFilePanel } from "@/app/runs/[runId]/raw-file-panel";
import { ResultsPanel } from "@/app/runs/[runId]/results-panel";
import { CancelJob, DeleteRun, StartInspect } from "@/app/runs/[runId]/run-controls";
import { ConfirmDialog } from "@/components/confirm-dialog";
import type { RawFileView } from "@/lib/raw-record";
import { bannedWordsIn } from "../helpers/banned";
import { render, type Rendered } from "../helpers/render";

// Slice 5b, fix round 1, the screens.

vi.mock("next/navigation", () => ({ unstable_rethrow: () => {} }));
const lost = vi.hoisted(() => async () => {
  throw new TypeError("Failed to fetch");
});
vi.mock("@/app/runs/[runId]/actions", () => ({ deleteRun: lost, cancelJob: lost, startInspect: lost }));
HTMLDialogElement.prototype.showModal ??= function (this: HTMLDialogElement) {
  this.setAttribute("open", "");
};
HTMLDialogElement.prototype.close ??= function (this: HTMLDialogElement) {
  this.removeAttribute("open");
};

const RUN = "9a8b7c6d5e4f30211203f4e5d6c7b8a9";
let shown: Rendered | null = null;
beforeEach(() => {
  shown = null;
});
afterEach(() => shown?.unmount());
const nameOf = (b: Element) => (b.querySelector("[data-slot='label-visible']")?.textContent ?? b.textContent ?? "").trim();
const button = (name: string, at = 0) => [...shown!.container.querySelectorAll("button")].filter((b) => nameOf(b) === name)[at]!;
const text = (html: string) => html.replace(/<[^>]+>/g, " ").replace(/&#x27;/g, "'").replace(/\s+/g, " ").trim();

describe("item 4: once the work has started, the dialog cannot say it was kept", () => {
  it.each(["destructive", "primary"] as const)("%s: Keep is off and Escape is refused until it ends, then both work", async (tone) => {
    const ends: (() => void)[] = [];
    const work = vi.fn(() => new Promise<void>((resolve) => ends.push(resolve)));
    shown = await render(
      <ConfirmDialog opener="Go" title="Go?" body="Body." keepLabel="Keep it" confirmLabel="Do it" confirmPendingLabel="Doing…" confirm={work} tone={tone} />,
    );
    const dialog = shown.container.querySelector("dialog")!;
    const cancel = () => dialog.dispatchEvent(new Event("cancel", { cancelable: true }));
    // Chrome gives a second Escape no cancel event that can be refused, so the key is refused too,
    // wherever the focus went when the pressed button was disabled.
    const escape = () => document.body.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    await act(async () => button("Go").click());
    expect(button("Keep it").disabled).toBe(false);
    expect([cancel(), escape()]).toEqual([true, true]);
    await act(async () => button("Do it").click());
    expect(work).toHaveBeenCalledTimes(1);
    expect(button("Keep it").disabled).toBe(true);
    expect([cancel(), escape()]).toEqual([false, false]);
    expect(dialog.open).toBe(true);
    await act(async () => ends[0]!());
    expect(dialog.open).toBe(false);
    expect(button("Keep it").disabled).toBe(false);
    expect([cancel(), escape()]).toEqual([true, true]);
  });
});

describe("item 5: an answer that never came claims nothing", () => {
  const alert = () => shown!.container.querySelector("[role='alert']")!;
  it("Delete: whether it was deleted is not known, and the list of runs is one link away", async () => {
    shown = await render(<DeleteRun runId={RUN} />);
    await act(async () => button("Delete this run", 1).click());
    expect(alert().textContent).toBe("No answer came back, so whether the run was deleted is not known.Open the list of runs to see whether this run is still there.");
    expect(alert().querySelector("a")!.getAttribute("href")).toBe("/");
    expect(alert().querySelector("a")!.className).toContain("underline");
  });
  it.each([
    ["Cancel Inspect", 1, <CancelJob key="c" runId={RUN} job="inspect" />],
    ["Start Inspect", 0, <StartInspect key="s" runId={RUN} />],
  ])("%s", async (name, at, control) => {
    shown = await render(control);
    await act(async () => button(name, at).click());
    expect(alert().textContent).toBe("No answer came back, so whether this press changed anything is not known.Reload the page to see where the run is.");
  });
});

describe("item 21: the verdicts are read before a button is reached", () => {
  const read = {
    kind: "ok",
    scores: { results: [{ useCase: "collections_bot", title: "Collections bot", verdict: "ready", exportMark: "not_for_live_outreach" }] },
  } as unknown as Parameters<typeof ResultsPanel>[0]["read"];
  it("Readiness first in the page, Downloads second, and the outreach words name the masked file", () => {
    const html = renderToStaticMarkup(<ResultsPanel runId={RUN} downloads={{ pack: 1, masked: null }} read={read} />);
    expect(html.indexOf('data-testid="readiness-summary"')).toBeLessThan(html.indexOf('data-testid="downloads"'));
    expect(text(html)).toContain("The masked file is not for live outreach.");
    expect(text(html)).not.toContain("Marked not");
  });
  it("item 27: a missing file says how to get it", () => {
    const words = text(renderToStaticMarkup(<ResultsPanel runId={RUN} downloads={{ pack: null, masked: null }} read={read} />));
    expect(words).toContain("The evidence pack is not in this run's folder. Start a new run with the original file to write it again.");
    expect(words).toContain("The masked file is not in this run's folder. Start a new run with the original file to write it again.");
  });
});

it("item 23: the delete dialog names the run and says three things", async () => {
  shown = await render(<DeleteRun runId={RUN} />);
  expect(shown.container.querySelector("dialog h2")!.textContent).toBe("Delete run 9a8b7c6d?");
  const lines = [...shown.container.querySelectorAll("#confirm-body p")].map((p) => p.textContent);
  expect(lines).toEqual([
    "This cannot be undone. It deletes the run's details, results, review, masked file and evidence pack, and the uploaded file if it is still here.",
    "Copies you have downloaded stay where you saved them.",
    "PrepGate keeps a short record: the run id, the times, and the uploaded file's fingerprint (SHA-256) and size.",
  ]);
});

describe("items 24 and 27: the raw file panel", () => {
  const deleted = { kind: "deleted", sha256: "a".repeat(64), sizeBytes: 7, deletedAt: "2026-12-26T10:00:00+00:00", why: "Apply no longer needed the file." } as const;
  const views: [RawFileView, "check" | "warn"][] = [
    [deleted, "check"],
    [{ ...deleted, kind: "several" }, "check"],
    [{ kind: "still_there" }, "warn"],
    [{ kind: "unknown" }, "warn"],
    [{ kind: "being_deleted" }, "warn"],
    [{ kind: "no_record" }, "warn"],
    [{ kind: "already_absent" }, "warn"],
    [{ kind: "not_deleted" }, "warn"],
    [{ kind: "moved" }, "warn"],
    [{ kind: "folder_missing" }, "warn"],
  ];
  it.each(views)("%o has the %s icon", (view, icon) => {
    const html = renderToStaticMarkup(<RawFilePanel view={view} />);
    expect(html.includes("text-pass")).toBe(icon === "check");
    expect(html.includes("text-warn")).toBe(icon === "warn");
    expect(bannedWordsIn(text(html))).toEqual([]);
  });
  it("names the hash for a person, and leaves out a reason the page has given already", () => {
    expect(text(renderToStaticMarkup(<RawFilePanel view={deleted} />))).toContain("SHA-256 (file fingerprint)");
    const html = text(renderToStaticMarkup(<RawFilePanel view={{ ...deleted, why: null }} />));
    expect(html).not.toContain("Why");
    expect(html).toContain("Deleted 26 Dec 2026");
  });
  it("a file still there says what to do if it stays", () => {
    expect(text(renderToStaticMarkup(<RawFilePanel view={{ kind: "still_there" }} />))).toContain("If this stays, check the run folder and delete the file by hand.");
  });
});
